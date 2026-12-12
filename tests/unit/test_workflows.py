import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.profile import encode_document
from devtool_core.cli import main
from devtool_core.config import read_project
from devtool_core.model import DevtoolError
from devtool_core.planning.planner import make_plan
from devtool_core.execution.runner import execute


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name);self.config=self.root/'devtool.toml'
        env=patch.dict(os.environ,{'DEVTOOL_STATE_HOME':str(self.root/'state')});env.start();self.addCleanup(env.stop)

    def load(self,text): self.config.write_bytes(encode_document(text));return read_project(self.config)

    def cli(self,*args):
        out,err=io.StringIO(),io.StringIO()
        with contextlib.redirect_stdout(out),contextlib.redirect_stderr(err):code=main(['--project',str(self.root),*args])
        return code,out.getvalue(),err.getvalue()

    def test_configured_flags_and_derived_defaults(self):
        self.load({'parameters': {'platform': {'default': 'arm64'},
                            'jobs': {'type': 'integer', 'derive': 'half_cpus'},
                            'profile': {'default': 'release', 'choices': ['debug', 'release']}},
             'options': {'platform': 'platform',
                         'jobs': 'jobs',
                         'debug': {'parameter': 'profile', 'value': 'debug'},
                         'release': {'parameter': 'profile', 'value': 'release'}},
             'commands': {'build': ['echo', '{{platform}}', '{{jobs}}', '{{profile}}']}})
        with patch('devtool_core.planning.parameters.os.sched_getaffinity',return_value=set(range(96))):
            code,out,_=self.cli('plan','build');self.assertEqual(code,0)
            self.assertEqual(json.loads(out)['steps'][0]['argv'],['echo','arm64','48','release'])
        code,out,_=self.cli('plan','build','--platform','phytium','--jobs','8','--debug')
        self.assertEqual(code,0);self.assertEqual(json.loads(out)['steps'][0]['argv'],['echo','phytium','8','debug'])
        self.assertNotEqual(self.cli('plan','build','--debug','--release')[0],0)

    def test_fixed_parameters_keep_typed_defaults_in_selected_profiles(self):
        self.load({
            "parameters": {
                "format": {"default": "plain", "fixed": True},
                "revision": {"type": "integer", "default": 0, "fixed": True},
                "preview": {"type": "boolean", "default": False, "fixed": True},
                "jobs": {"type": "integer", "default": 1, "fixed": False},
            },
            "commands": {"build": ["echo", "{{format}}", "{{revision}}", "{{preview}}", "{{jobs}}"]},
        })
        selected = self.root / "variant.toml"
        selected.write_text('include = "devtool.toml"\n[parameters.format]\ndefault = "text"\n')
        project = read_project(selected)
        self.assertEqual(make_plan(project, "build", {"jobs": "8"}).steps[0].argv,
                         ("echo", "text", "0", "false", "8"))
        for key, value in (("format", "plain"), ("revision", "0"), ("preview", "true")):
            with self.subTest(key=key), self.assertRaisesRegex(DevtoolError, f"cannot override fixed parameter {key}"):
                make_plan(project, "build", {key: value})

    def test_fixed_parameter_must_have_an_explicit_default_and_boolean_flag(self):
        for spec in ({"fixed": True}, {"fixed": True, "derive": "home"},
                     {"fixed": "true", "default": "a"}, {"fixed": 1, "default": "a"}):
            error = "fixed parameter mode requires" if spec["fixed"] is True else "mode.fixed must be boolean"
            with self.subTest(spec=spec), self.assertRaisesRegex(DevtoolError, error):
                self.load({"parameters": {"mode": spec}, "commands": {"build": "echo ok"}})

    def test_fixed_parameters_reject_cli_assignments_before_execution(self):
        self.load({
            "parameters": {"mode": {"default": "normal", "fixed": True}},
            "options": {"mode": "mode", "fast": {"parameter": "mode", "value": "fast"}},
            "tasks": {"build": {"forward_args": True, "commands": [
                [sys.executable, "-c", "open('ran', 'w').close()", "{{mode}}"]
            ]}},
        })
        for action in (("plan", "build"), ("build",), ("task", "build")):
            for flags in (("--set", "mode=normal"), ("--mode", "fast"), ("--fast",)):
                with self.subTest(action=action, flags=flags):
                    code, _, error = self.cli(*action, *flags)
                    self.assertNotEqual(code, 0)
                    self.assertIn("cannot override fixed parameter mode", error)
                    self.assertFalse((self.root / "ran").exists())
                    self.assertFalse((self.root / "state").exists())
        code, out, err = self.cli("plan", "build", "--", "--mode", "fast")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["steps"][0]["argv"][-3:], ["normal", "--mode", "fast"])

    def test_conditional_dependencies_do_not_execute_inactive_branches(self):
        project=self.load({'parameters': {'profile': {'default': 'release'}},
             'commands': {'expensive': 'echo should-not-run'},
             'tasks': {'debug': {'when': {'profile': 'debug'},
                                 'dependencies': ['expensive'],
                                 'commands': 'echo debug'},
                       'release': {'when': {'profile': 'release'}, 'commands': 'echo release'},
                       'build': {'dependencies': ['debug', 'release']}}})
        plan=make_plan(project,'build');self.assertEqual(plan.tasks,('release','build'))
        self.assertEqual(plan.steps[0].argv,('echo','release'))
        self.assertEqual(make_plan(project,'build',{'profile':'debug'}).tasks,('expensive','debug','build'))
        with self.assertRaisesRegex(DevtoolError,'disabled'):make_plan(project,'debug')

    def test_per_step_workdirs_and_conditional_steps(self):
        (self.root/'web').mkdir();(self.root/'backend').mkdir()
        project=self.load({'parameters': {'mode': {'default': 'test'}},
             'tasks': {'build': {'env': {'COMMON': 'yes'},
                                 'steps': [{'command': 'echo frontend', 'cwd': 'web'},
                                           {'command': 'echo backend',
                                            'cwd': 'backend',
                                            'env': {'MODE': '{{mode}}'}},
                                           {'command': 'echo release', 'when': {'mode': 'release'}}]}}})
        plan=make_plan(project,'build');self.assertEqual(len(plan.steps),2)
        self.assertEqual(plan.steps[1].cwd,self.root/'backend');self.assertEqual(plan.steps[1].env,{'COMMON':'yes','MODE':'test','DEVTOOL_CONFIG':str(self.config),'DEVTOOL_PROJECT_ROOT':str(self.root)})
        self.assertEqual(len(make_plan(project,'build',{'mode':'release'}).steps),3)

    def test_recovery_and_cleanup_preserve_original_failure(self):
        commands=lambda text:[sys.executable, '-c', text]
        self.load({"tasks": {"deploy": {
            "commands": [commands("raise SystemExit(7)")],
            "on_failure": [commands("from pathlib import Path; Path('recovery').touch()")],
            "cleanup": [commands("from pathlib import Path; Path('cleanup').touch()")]
        }}})
        code,out,_=self.cli('deploy','--json');self.assertEqual(code,7)
        record=json.loads(out);self.assertEqual([s['phase'] for s in record['steps']],['command','on_failure','cleanup'])
        self.assertEqual(record['status'],'FAILED');self.assertTrue((self.root/'recovery').exists());self.assertTrue((self.root/'cleanup').exists())

    def test_unknown_ssh_outcome_skips_recovery(self):
        self.load({'targets': {'lab': {'kind': 'ssh', 'host': 'dev@example.invalid', 'workdir': '/srv/demo'}},
             'tasks': {'deploy': {'target': 'lab',
                                  'commands': ['echo activate'],
                                  'on_failure': ['echo rollback'],
                                  'cleanup': ['echo cleanup']}}})
        with patch('devtool_core.execution.runner.run_step',return_value=(255,False)) as run:
            code,out,_=self.cli('deploy','--json')
        self.assertEqual(code,255);self.assertEqual(json.loads(out)['status'],'INTERRUPTED_UNKNOWN');self.assertEqual(run.call_count,1)

    def test_native_transfer_unknown_outcome_skips_recovery(self):
        self.load({"targets": {"lab": {"kind": "ssh", "host": "dev@example.invalid", "workdir": "/srv/demo"}},
                   "tasks": {"deploy": {"transfers": [{"kind": "oci-delta", "target": "lab",
                                                        "image": "fixture:1", "destination": "cache"}],
                                        "commands": ["echo activate"], "on_failure": ["echo rollback"],
                                        "cleanup": ["echo cleanup"]}}})
        with patch("devtool_core.execution.runner.run_step", return_value=(255, False)) as run, \
                patch("devtool_core.execution.runner.shutil.which", return_value="/usr/bin/fixture"):
            code, out, _ = self.cli("deploy", "--json")
        record = json.loads(out)
        self.assertEqual(code, 255)
        self.assertEqual(record["status"], "INTERRUPTED_UNKNOWN")
        self.assertEqual(record["steps"][0]["status"], "INTERRUPTED_UNKNOWN")
        self.assertEqual(run.call_count, 1)

    def test_preflight_only_task(self):
        self.load({'tasks': {'doctor': {'tools': ['devtool-definitely-missing-fixture'], 'requires': ['missing']}}})
        code,out,_=self.cli('doctor','--check');self.assertEqual(code,1)
        self.assertEqual(json.loads(out)['missing_required_tools'],['devtool-definitely-missing-fixture'])
        self.assertTrue(json.loads(out)['missing_required_paths'])


    def test_declarative_host_fallback_mapping_and_negative_condition(self):
        (self.root / "marker").touch()
        project = self.load({"parameters": {
            "given": {"default": ""},
            "auto": {"derive": {"kind": "file_exists", "path": "marker", "exists": "native", "missing": "other"}},
            "effective": {"derive": {"kind": "first", "parameters": ["given", "auto"]}},
            "mapped": {"derive": {"kind": "map", "parameter": "effective", "values": {"native": "local"}}},
            "quoted": {"derive": {"kind": "shell_quote", "parameter": "given"}}
        }, "tasks": {"build": {"steps": [
            {"command": ["echo", "{{effective}}", "{{mapped}}"], "when": {"given": ""}},
            {"command": ["echo", "{{given}}", "{{quoted}}"], "when": {"given": {"not": ""}}}
        ]}}})
        self.assertEqual(make_plan(project, "build").steps[0].argv, ("echo", "native", "local"))
        plan = make_plan(project, "build", {"given": "a b; literal"})
        self.assertEqual(plan.steps[0].argv, ("echo", "a b; literal", "'a b; literal'"))
        self.assertFalse((self.root / "state").exists())
        cyclic = self.load({"parameters": {
            "a": {"derive": {"kind": "first", "parameters": ["b"]}},
            "b": {"derive": {"kind": "first", "parameters": ["a"]}}
        }, "commands": {"build": ["echo", "{{a}}"]}})
        with self.assertRaisesRegex(DevtoolError, "cyclic"):
            make_plan(cyclic, "build")


    def test_conditional_arguments_are_explicit_argv(self):
        project = self.load({"parameters": {"name": {"default": ""}, "debug": {"type": "boolean", "default": False},
                                            "label": {"derive": {"kind": "format", "template": "label-{{name}}"}}},
                             "tasks": {"build": {"steps": [{"command": ["echo", "{{label}}"],
                                 "arguments": [{"argv": ["--debug"], "when": {"debug": True}},
                                               {"argv": ["--name", "{{name}}"], "when": {"name": {"not": ""}}}]}]}}})
        self.assertEqual(make_plan(project, "build").steps[0].argv, ("echo", "label-"))
        self.assertEqual(make_plan(project, "build", {"name": "with space", "debug": "true"}).steps[0].argv,
                         ("echo", "label-with space", "--debug", "--name", "with space"))
