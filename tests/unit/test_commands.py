"""The one-file configuration workflow must remain simple and language-agnostic."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.cli import main
from devtool_core.config import read_project, read_identity
from devtool_core.model import DevtoolError
from devtool_core.planning.planner import make_plan


class Commands(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.base=Path(temp.name);self.root=self.base/'demo project';self.root.mkdir()
        self.config=self.root/'devtool.json'
        env=patch.dict(os.environ, {'DEVTOOL_STATE_HOME':str(self.base/'state')});env.start();self.addCleanup(env.stop)

    def call(self,*args):
        stdout,stderr=io.StringIO(),io.StringIO()
        with contextlib.redirect_stdout(stdout),contextlib.redirect_stderr(stderr):
            code=main(['--project',str(self.root),*args])
        return code,stdout.getvalue(),stderr.getvalue()

    def load(self,text):
        self.config.write_text(json.dumps(text))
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

    def test_backend_delegates_native_arguments_and_engine_controls(self):
        script = self.root / 'backend.py'
        script.write_text('import json,sys\nfrom pathlib import Path\nPath("received.json").write_text(json.dumps(sys.argv[1:]))\nprint(sys.argv[1:])\n')
        project = self.load({"backend": {"command": [sys.executable, "backend.py"],
                                         "actions": ["clone", "build", "deploy", "custom"]},
                             "commands": {"doctor": "echo ready"}})
        self.assertEqual(set(project.tasks), {'clone', 'build', 'deploy', 'custom', 'doctor'})
        args = ['ran', '--platform', 'arm64', '--jobs=8', '--path', 'with spaces; literal', '--only', 'a', 'b']
        expected = [sys.executable, 'backend.py', 'build', *args]
        for invocation in (('plan', 'build', *args), ('build', *args, '--dry-run'), ('build', *args, '--check')):
            code, out, err = self.call(*invocation)
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)['steps'][0]['argv'], expected)
            self.assertFalse((self.root / 'received.json').exists())
        code, out, err = self.call('build', *args, '--json', '--', '--check', '--json')
        self.assertEqual(code, 0, err)
        record = json.loads(out)
        self.assertEqual(record['plan']['steps'][0]['argv'], [*expected, '--check', '--json'])
        self.assertEqual(json.loads((self.root / 'received.json').read_text()), ['build', *args, '--check', '--json'])
        code, _, err = self.call('custom', '--help')
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads((self.root / 'received.json').read_text()), ['custom', '--help'])

    def test_backend_and_native_download_share_task_sources(self):
        source = self.root / 'source'
        source.mkdir()
        actual = source / 'real'
        actual.mkdir()
        (source / 'component').symlink_to(actual, target_is_directory=True)
        data = {'backend': {'command': 'echo backend', 'actions': ['clone', 'update']},
                'tasks': {'component': {'source': {'url': 'https://example.invalid/component.git',
                                                  'branch': 'main', 'groups': ['core'],
                                                  'aliases': ['source/real']}}}}
        project = self.load(data)
        self.assertIn('clone', project.tasks)
        self.assertIn('download.core', project.tasks)
        code, out, err = self.call('plan', 'clone', 'core', '--list')
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)['steps'][0]['argv'], ['echo', 'backend', 'clone', 'core', '--list'])
        data['tasks']['component']['source'].pop('aliases')
        with self.assertRaisesRegex(DevtoolError, 'symlink'):
            self.load(data)

    def test_backend_conflicts_fail_early(self):
        for actions, extra in ((["plan"], {}), ([], {}), (["clone", "clone"], {}),
                               (["build"], {"commands": {"build.ran": "make"}})):
            with self.subTest(actions=actions), self.assertRaises(DevtoolError):
                self.load({"backend": {"command": "echo backend", "actions": actions}, **extra})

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
        self.assertEqual(code,0);self.assertIn('commands', json.loads(self.config.read_text()))
        self.assertIn('test',read_project(self.config).tasks)

    def test_global_environment_defaults_apply_to_shortcut_and_full_tasks(self):
        project=self.load({'defaults': {'env': {'COMMON': 'base', 'MODE': 'default'}},
             'commands': {'first': 'echo first'},
             'tasks': {'second': {'commands': 'echo second', 'env': {'MODE': 'override'}}}})
        self.assertEqual(make_plan(project,'first').steps[0].env,{'COMMON':'base','MODE':'default'})
        self.assertEqual(make_plan(project,'second').steps[0].env,{'COMMON':'base','MODE':'override'})

    def test_existing_project_templates_are_complete_task_configs(self):
        base=Path(__file__).resolve().parents[2]/'examples/projects'
        cases={'smart-alarm':('build.web','ota.air780egg','verify.browser','export.all'),
               'zippos':('build.miniapp','remote.prepare','payment.check','notify.retry','beta.recover'),
               'ntn-workspace':('clone.ran','build.core','deploy.ue','test.all','status')}
        for name,tasks in cases.items():
            project=read_project(base/name/'devtool.json')
            for task in tasks: self.assertIn(task,project.tasks)
            for task in project.tasks:make_plan(project,task)

    def test_reusable_template_and_optional_blocks(self):
        base = Path(__file__).resolve().parents[2]
        template = json.loads((base / 'templates/devtool.json').read_text())
        project = self.load(template)
        self.assertEqual(set(project.tasks), {'doctor'})
        self.assertEqual(project.default_module, 'all')
        self.assertEqual(make_plan(project, 'doctor').steps[0].argv, ('uname', '-m'))
        self.assertEqual(self.call('validate')[0], 0)
        self.load({**template, "transfer_history": {"enabled": True}})
        code, out, err = self.call('plan', 'doctor')
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)['transfer_history'],
                         {'enabled': True, 'path': str(self.root / '.devtool/transfer-history.jsonl'),
                          'max_records': 1000})
        self.assertFalse((self.root / '.devtool').exists())
        complete = json.loads((base / 'examples/complete/devtool.json').read_text())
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
                          'registry.example.invalid/team/builder:1'])
        self.assertFalse((self.root / 'source').exists())
        plan = make_plan(project, 'build.all', {'profile': 'debug', 'jobs': '8'})
        self.assertEqual(plan.steps[0].argv,
                         ('./scripts/build.sh', '--profile', 'debug', '--jobs', '8'))

    def test_only_strict_json_is_accepted(self):
        for source in ('[]', '{"commands": {"x": "true", "x": "false"}}',
                       '{"commands": {"x": "true"}, "schema": NaN}', '[commands]\nx="true"'):
            with self.subTest(source=source):
                self.config.write_text(source)
                self.assertNotEqual(self.call('validate')[0], 0)
                self.assertNotEqual(self.call('plan', 'x')[0], 0)
        legacy = self.root / 'devtool.toml'
        legacy.write_text('[commands]\nx="true"')
        self.config.unlink()
        self.assertNotEqual(self.call('validate')[0], 0)
        with self.assertRaisesRegex(DevtoolError, 'JSON file'):
            read_project(legacy)
