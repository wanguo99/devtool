"""The one-file configuration workflow must remain simple and language-agnostic."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from devtool_core.profile import encode_document
from devtool_core.cli import main
from devtool_core.config import read_project, read_identity
from devtool_core.model import DevtoolError
from devtool_core.planning.planner import make_plan


class Commands(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.base=Path(temp.name);self.root=self.base/'demo project';self.root.mkdir()
        self.config=self.root/'devtool.toml'
        env=patch.dict(os.environ, {'DEVTOOL_STATE_HOME':str(self.base/'state')});env.start();self.addCleanup(env.stop)

    def call(self,*args):
        stdout,stderr=io.StringIO(),io.StringIO()
        with contextlib.redirect_stdout(stdout),contextlib.redirect_stderr(stderr):
            code=main(['--project',str(self.root),*args])
        return code,stdout.getvalue(),stderr.getvalue()

    def load(self,text):
        self.config.write_bytes(encode_document(text))
        return read_project(self.config)

    def test_minimal_one_file_no_metadata_or_plugins(self):
        project=self.load({'commands': {'build': 'make -j8',
                          'deploy': ['./scripts/deploy.sh'],
                          'status': 'docker compose ps',
                          'backup': ['python3', 'scripts/backup.py']}})
        self.assertEqual(project.name,'demo-project')
        self.assertEqual(read_identity(self.config).name,project.name)
        for action,argv in [('build',['make','-j8']),('deploy',['./scripts/deploy.sh']),('status',['docker','compose','ps']),('backup',['python3','scripts/backup.py'])]:
            code,out,_=self.call('plan',action)
            self.assertEqual(code,0);self.assertEqual(json.loads(out)['steps'][0]['argv'],argv)
        self.assertFalse((self.base/'state').exists())

    def test_unused_profile_argument_fails_before_planning_or_running(self):
        self.config.write_bytes(encode_document({
            "command_parts": {"extra_args": []},
            "commands": {"build": [sys.executable, "-c", "open('ran', 'w').close()", {"part": "extra_args"}]},
        }))
        (self.root / "variant.toml").write_text('include = "devtool.toml"\n[command_parts]\nextra_arg = ["--debug"]\n')
        for args in (("validate",), ("plan", "build"), ("build",)):
            with self.subTest(args=args):
                code, _, error = self.call(*args, "--profile", "variant.toml")
                self.assertNotEqual(code, 0)
                self.assertRegex(error, "variant.toml.*unused command part 'extra_arg'.*'extra_args'")
                self.assertFalse((self.root / "ran").exists())
                self.assertFalse((self.base / "state").exists())

    def test_custom_command_direct_execution_and_argument_forwarding(self):
        self.load({'commands': {'backup': [sys.executable, '-c', 'import sys; print(sys.argv[1:])'],
                          'inspect.db': ['echo', 'DB']}})
        args=['--scope','a b; $(literal)','--json','']
        code,out,err=self.call('backup','--json','--',*args)
        self.assertEqual(code,0);record=json.loads(out)
        self.assertEqual(record['plan']['steps'][0]['argv'][-4:],args)
        self.assertIn('--scope',err)
        code,out,_=self.call('plan','inspect','db','--','--check')
        self.assertEqual(code,0);self.assertEqual(json.loads(out)['steps'][0]['argv'],['echo','DB','--check'])

    def test_multiple_configs_and_default_symlink_share_project_root(self):
        profiles = self.root / "configs"
        profiles.mkdir()
        for name, platform in (("alpha", "target-a"), ("beta", "target-b")):
            (profiles / (name + ".toml")).write_bytes(encode_document({
                "transfer_history": {"enabled": True, "path": ".cache/transfer.jsonl"},
                "tasks": {"component": {"source": {"url": "https://example.invalid/component.git"},
                    "build_commands": [["echo", "--platform", platform]]}}}))
        self.config.symlink_to("configs/alpha.toml")
        for selected, platform, options in (("alpha", "target-a", ()), ("beta", "target-b", ("--profile", "configs/beta.toml"))):
            path = profiles / (selected + ".toml")
            code, out, err = self.call("plan", "build", "component", *options)
            self.assertEqual(code, 0, err)
            plan = json.loads(out)
            self.assertEqual(plan["root"], str(self.root))
            self.assertEqual(plan["config"], str(path))
            self.assertEqual(plan["steps"][0]["cwd"], str(self.root))
            self.assertEqual(plan["steps"][0]["argv"], ["echo", "--platform", platform])
            self.assertEqual(plan["steps"][0]["env"]["DEVTOOL_CONFIG"], str(path))
            self.assertEqual(plan["steps"][0]["env"]["DEVTOOL_PROJECT_ROOT"], str(self.root))
            self.assertEqual(plan["transfer_history"]["path"], str(self.root / ".cache/transfer.jsonl"))
            code, out, err = self.call("plan", "download", "component", *options)
            self.assertEqual(code, 0, err)
            argv = json.loads(out)["steps"][0]["argv"]
            self.assertEqual(argv[argv.index("--root") + 1], str(self.root))
            self.assertEqual(argv[argv.index("--path") + 1], "source/component")
        self.assertFalse((self.root / "source").exists())
        self.assertFalse((profiles / "source").exists())
        self.assertNotEqual(self.call("exec", "--profile", "missing.toml", "--", "true")[0], 0)

    def test_config_selection_from_subdirectory_and_init(self):
        self.load({"commands": {"test": ["echo", "default"]}})
        child = self.root / "nested"
        child.mkdir()
        alternate = self.root / "profiles/alternate.toml"
        code, _, err = self.call("init", "--profile", "profiles/alternate.toml")
        self.assertEqual(code, 0, err)
        self.assertTrue(alternate.is_file())
        self.assertNotEqual(self.call("init", "--profile", "profiles/alternate.toml")[0], 0)
        with patch("pathlib.Path.cwd", return_value=child), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["plan", "test", "--profile", "profiles/alternate.toml"]), 0)
            self.assertEqual(json.loads(out.getvalue())["root"], str(self.root))

    def test_config_command_selects_default_and_preserves_temporary_override(self):
        self.config = self.root / "output/.profile.toml"
        profiles = self.root / "configs"
        profiles.mkdir()
        first, second = profiles / "a.toml", profiles / "b.toml"
        for path, name in ((first, "a"), (second, "b")):
            path.write_bytes(encode_document({"commands": {"test": ["echo", name]}}))
        self.assertEqual(self.call("config", "--profile", "configs/a.toml")[0], 0)
        self.assertTrue(self.config.is_symlink())
        self.assertFalse((self.root/"devtool.toml").exists())
        self.assertEqual(self.config.readlink(), Path("../configs/a.toml"))
        self.assertIn("Profile: configs/a.toml", self.call("config", "--show")[1])
        self.assertIn(str(second), self.call("validate", "--profile", "configs/b.toml")[1])
        self.assertEqual(self.config.resolve(), first)
        self.assertEqual(self.call("config", "--profile", "configs/b.toml")[0], 0)
        self.assertEqual(self.config.readlink(), Path("../configs/b.toml"))
        code, out, err = self.call("plan", "test")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["steps"][0]["argv"], ["echo", "b"])
        invalid = profiles / "invalid.toml"
        invalid.write_text('{"commands":{"test":[]}}')
        self.assertNotEqual(self.call("config", "--profile", "configs/invalid.toml")[0], 0)
        self.assertNotEqual(self.call("config", "--profile", "configs/missing.toml")[0], 0)
        self.assertNotEqual(self.call("config", "--profile", "configs/a.toml", "--profile", "configs/b.toml")[0], 0)
        self.assertEqual(self.config.resolve(), second)
        self.assertFalse((self.base / "state").exists())

    def test_numbered_menu_hidden_default_and_cancel(self):
        class Terminal(io.StringIO):
            def isatty(self):
                return True
        directory = self.root / "configs"
        (directory/"nested").mkdir(parents=True)
        first, second = directory/"a.toml", directory/"nested/b.toml"
        for path in (first, second):
            path.write_bytes(encode_document({"commands":{"test":["echo",path.stem]}}))
        (directory/"invalid.toml").write_text('{"commands":{}}')
        (self.root/"unrelated.toml").write_text('{"unrelated":true}')
        (self.root/"source").mkdir()
        (self.root/"source/ignored.toml").write_text(first.read_text())
        (directory/"links").symlink_to(self.root/"source",target_is_directory=True)
        hidden = self.root/"output/.profile.toml"
        with patch("sys.stdin",Terminal("90\nwrong\n2\n")):
            code,out,err=self.call("config","--profile")
        self.assertEqual(code,0,err)
        self.assertIn("1. configs/a.toml",out)
        self.assertIn("2. configs/nested/b.toml",out)
        self.assertNotIn("ignored.toml",out)
        self.assertNotIn("invalid.toml",out)
        self.assertIn("Invalid selection",out)
        self.assertEqual(hidden.resolve(),second)
        for answer in ("0\n","\n",""):
            with patch("sys.stdin",Terminal(answer)):
                self.assertEqual(self.call("config","--profile")[0],0)
            self.assertEqual(hidden.resolve(),second)
        stdin=io.StringIO("1\n")
        with patch.object(stdin,"isatty",return_value=True),patch("sys.stdin",stdin):
            self.assertEqual(self.call("config","--profile")[0],0)
        self.assertEqual(hidden.resolve(),first)
        with patch("pathlib.Path.cwd",return_value=directory/"nested"):
            self.assertIn("configs/a.toml",self.call("config","--show")[1])
        self.assertFalse(self.config.exists())

    def test_hidden_selection_precedes_legacy_and_dangling_does_not_fallback(self):
        self.load({"commands":{"test":["echo","legacy"]}})
        alternate=self.root/"alternate.toml"
        alternate.write_bytes(encode_document({"commands":{"test":["echo","hidden"]}}))
        self.assertEqual(self.call("config", "--profile", alternate.name)[0], 0)
        self.assertIn("alternate.toml", self.call("config", "--show")[1])
        alternate.unlink()
        self.assertNotEqual(self.call("config", "--show")[0], 0)
        self.assertNotEqual(self.call("validate")[0], 0)
        self.assertEqual(self.call("config", "--profile", "devtool.toml")[0], 0)
        self.assertEqual((self.root/"output/.profile.toml").resolve(),self.config)
        self.assertFalse(self.config.is_symlink())

    def test_config_never_overwrites_regular_configuration(self):
        self.load({"commands": {"test": ["true"]}})
        original = self.config.read_bytes()
        alternate = self.root / "alternate.toml"
        alternate.write_bytes(encode_document({"commands": {"test": ["false"]}}))
        code, _, error = self.call("config", "--profile", "alternate.toml")
        self.assertEqual(code, 0, error)
        self.assertEqual((self.root/"output/.profile.toml").resolve(), alternate)
        self.assertEqual(self.config.read_bytes(), original)
        self.assertFalse(self.config.is_symlink())
        self.assertEqual(self.call("config", "--profile", "devtool.toml")[0], 0)

    def test_removed_backend_is_rejected(self):
        with self.assertRaisesRegex(DevtoolError, "backend"):
            self.load({"backend": {"command": ["echo"], "actions": ["build"]},
                       "commands": {"doctor": "echo ready"}})

    def test_shorthand_sequences_and_full_task_dependencies(self):
        project=self.load({'commands': {'check': [['echo', 'one'], ['echo', 'two']], 'build': 'echo "a b"'},
             'tasks': {'release': {'dependencies': ['check', 'build'],
                                   'commands': ['echo ready', ['echo', 'deployed']]}}})
        plan=make_plan(project,'release')
        self.assertEqual([step.argv for step in plan.steps],[('echo','one'),('echo','two'),('echo','a b'),('echo','ready'),('echo','deployed')])
        with self.assertRaisesRegex(DevtoolError,'exactly one'):
            make_plan(project,'release',forwarded=('--force',))
        with self.assertRaisesRegex(DevtoolError,'exactly one'):
            make_plan(project,'check',forwarded=('--force',))

    def test_forward_only_requested_task_not_dependencies(self):
        self.load({'commands': {'check': 'echo check'},
             'tasks': {'deploy': {'dependencies': ['check'], 'commands': 'echo deploy'}}})
        code,out,_=self.call('plan','deploy','--','--target','test')
        self.assertEqual(code,0)
        self.assertEqual([item['argv'] for item in json.loads(out)['steps']],[['echo','check'],['echo','deploy','--target','test']])

    def test_explicit_shell_or_script_required_for_control_operators(self):
        with self.assertRaisesRegex(DevtoolError,'shell control'):
            self.load({'commands': {'build': 'echo a && echo b'}})
        project=self.load({'commands': {'build': ['sh', '-c', 'echo first && echo second']}})
        self.assertEqual(make_plan(project,'build').steps[0].argv,('sh','-c','echo first && echo second'))

    def test_duplicate_and_invalid_commands_fail_early(self):
        for config in ({'commands': {'build': 'make'}, 'tasks': {'build': {'commands': [['true']]}}}, {'commands': {'x': []}}, {'commands': {'x': ''}}, {'schema': 2, 'commands': {'x': 'true'}}):
            with self.subTest(config=config),self.assertRaises(DevtoolError): self.load(config)

    def test_reserved_name_can_be_executed_via_task(self):
        self.load({'commands': {'list': 'echo custom'}})
        code,out,_=self.call('plan','task','list')
        self.assertEqual(code,0);self.assertEqual(json.loads(out)['steps'][0]['argv'],['echo','custom'])

    def test_alias_and_typed_parameters_work_with_shorthand(self):
        project=self.load({'parameters': {'mode': {'default': 'release', 'choices': ['release', 'debug']}},
             'commands': {'compile': ['make', 'MODE={{mode}}']},
             'aliases': {'build': 'compile'}})
        code,out,_=self.call('plan','build','--set','mode=debug','--','-j8')
        self.assertEqual(code,0);self.assertEqual(json.loads(out)['steps'][0]['argv'],['make','MODE=debug','-j8'])

    def test_init_creates_compact_configuration(self):
        code,_,_=self.call('init')
        self.assertEqual(code,0);self.assertIn('commands', tomllib.loads(self.config.read_text()))
        self.assertIn('test',read_project(self.config).tasks)

    def test_global_environment_defaults_apply_to_shortcut_and_full_tasks(self):
        project=self.load({'defaults': {'env': {'COMMON': 'base', 'MODE': 'default'}},
             'commands': {'first': 'echo first'},
             'tasks': {'second': {'commands': 'echo second', 'env': {'MODE': 'override'}}}})
        self.assertEqual(make_plan(project,'first').steps[0].env,{'COMMON':'base','MODE':'default','DEVTOOL_CONFIG':str(self.config),'DEVTOOL_PROJECT_ROOT':str(self.root)})
        self.assertEqual(make_plan(project,'second').steps[0].env,{'COMMON':'base','MODE':'override','DEVTOOL_CONFIG':str(self.config),'DEVTOOL_PROJECT_ROOT':str(self.root)})

    def test_generic_example_configurations(self):
        base = Path(__file__).resolve().parents[2] / 'examples'
        for config in base.glob('*/devtool.toml'):
            project = read_project(config, allow_providers=True)
            for name in project.tasks:
                try:
                    make_plan(project, name)
                except DevtoolError as error:
                    self.assertIn("missing parameter", str(error))

    def test_reusable_template_and_optional_blocks(self):
        base = Path(__file__).resolve().parents[2]
        template = tomllib.loads((base / 'templates/devtool.toml').read_text())
        project = self.load(template)
        self.assertEqual(set(project.tasks), {'doctor'})
        self.assertEqual(project.default_module, 'all')
        self.assertEqual(make_plan(project, 'doctor').steps[0].argv, ('uname', '-m'))
        self.assertEqual(self.call('validate')[0], 0)
        self.load({**template, "transfer_history": {"enabled": True}})
        code, out, err = self.call('plan', 'doctor')
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)['transfer_history'],
                         {'enabled': True, 'path': str(self.root / 'output/state/transfer-history.jsonl'),
                          'max_records': 1000})
        self.assertFalse((self.root / '.devtool').exists())
        complete = tomllib.loads((base / 'examples/complete/devtool.toml').read_text())
        project = self.load(complete)
        for task in project.tasks:
            make_plan(project, task)
        for operation in ('download', 'build', 'clean', 'deploy'):
            code, out, err = self.call('plan', operation, 'module-demo')
            self.assertEqual(code, 0, err)
            self.assertTrue(json.loads(out)['steps'])
        code, out, err = self.call('plan', 'download', 'builder-demo')
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)['steps'][0]['argv'],
                         ['docker', 'pull', '--platform', 'linux/amd64',
                          'registry.example.invalid/team/builder@sha256:' + '1' * 64])
        self.assertEqual(make_plan(project, 'build.module-demo').steps[0].argv[-1],
                         'TOOLS=sha256:' + '1' * 64)
        self.assertFalse((self.root / 'source').exists())
        plan = make_plan(project, 'build.all', {'profile': 'debug', 'jobs': '8'})
        self.assertEqual(plan.steps[0].argv,
                         ('./scripts/build.sh', '--profile', 'debug', '--jobs', '8'))

    def test_only_strict_toml_is_accepted(self):
        for source in ('[commands]\nx = "true"\nx = "false"', 'schema = nan',
                       'date = 2026-12-10', '{"commands":{"x":"true"}}'):
            with self.subTest(source=source):
                self.config.write_text(source)
                self.assertNotEqual(self.call('validate')[0], 0)
        old = self.root / 'devtool.json'
        old.write_text('{"commands":{"x":"true"}}')
        self.config.unlink()
        self.assertNotEqual(self.call('validate')[0], 0)
        with self.assertRaisesRegex(DevtoolError, 'TOML file'):
            read_project(old)
