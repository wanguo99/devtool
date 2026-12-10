import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from devtool_core.profile import encode_document
from devtool_core.artifacts import describe
from devtool_core.cli import main
from devtool_core.config import read_project
from devtool_core.model import DevtoolError
from devtool_core.planning.planner import make_plan
from devtool_core.execution.runner import execute
from devtool_core.execution.process import BoundedOutput
from devtool_core.execution.secrets import Redactor
from devtool_core.execution.state import StateStore, state_directory


class Operations(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.base = Path(base.name)
        self.root = self.base / 'project'
        self.root.mkdir()
        self.config = self.root / 'devtool.toml'
        self.store = StateStore(self.base / 'operations')

    def plan(self, commands, fields=None):
        self.config.write_bytes(encode_document({"schema": 1, "project": {"name": "demo"},
                                           "tasks": {"x": {"commands": commands, **(fields or {})}}}))
        return make_plan(read_project(self.config), 'x')

    def run_plan(self, plan, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            status = execute(plan, state_root=self.store.root, **kwargs)
        return status, out.getvalue() + err.getvalue()

    def latest(self):
        return self.store.history(1)[0]

    def test_successful_artifact_and_history(self):
        plan = self.plan([[sys.executable, '-c', "from pathlib import Path; Path('out').write_text('abc')"]], {'artifacts': ['out']})
        status, _ = self.run_plan(plan)
        self.assertEqual(status, 0)
        record = self.latest()
        self.assertEqual(record['status'], 'SUCCEEDED')
        self.assertEqual(record['artifacts'][0]['sha256'], hashlib.sha256(b'abc').hexdigest())
        self.assertEqual(record['plan']['digest'], plan.public()['digest'])
        self.assertEqual((self.store.operations / record['id'] / 'operation.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.store.read(record['id'])['id'], record['id'])
        with self.assertRaises(DevtoolError):
            self.store.read('../somewhere')

    def test_missing_artifact_stops_dependents(self):
        plan = self.plan([[sys.executable, '-c', 'pass']], {'artifacts': ['missing']})
        status, _ = self.run_plan(plan)
        self.assertNotEqual(status, 0)
        self.assertEqual(self.latest()['status'], 'FAILED')
        self.assertIn('missing declared artifact', self.latest()['error'])

    def test_directory_identity_and_external_link(self):
        folder = self.root / 'tree'
        folder.mkdir()
        (folder / 'file').write_text('one')
        before = describe(folder, self.root)
        (folder / 'file').write_text('two')
        self.assertNotEqual(before['sha256'], describe(folder, self.root)['sha256'])
        (folder / 'external').symlink_to(self.base / 'outside')
        with self.assertRaises(DevtoolError):
            describe(folder, self.root)

    def test_resource_lock_conflict(self):
        plan = self.plan([[sys.executable, '-c', 'pass']])
        with self.store.acquire(['project']):
            with self.assertRaisesRegex(DevtoolError, 'already locked'):
                self.run_plan(plan)
        self.assertEqual(self.run_plan(plan)[0],0)

    def test_timeout_is_recorded(self):
        plan = self.plan([[sys.executable, '-c', 'import time; time.sleep(30)']], {'timeout': 1})
        started = time.monotonic()
        self.assertEqual(self.run_plan(plan)[0],124)
        self.assertLess(time.monotonic()-started, 6)
        self.assertEqual(self.latest()['status'], 'TIMED_OUT')
        self.assertEqual(self.latest()['steps'][0]['status'], 'TIMED_OUT')

    def test_secret_reference_redacted_and_missing_is_preflight(self):
        plan = self.plan([[sys.executable, '-c', "import os; print(os.environ['APP_PASSWORD'])"]], {'secret_env': {'APP_PASSWORD': 'DEVTOOL_TEST_SECRET'}})
        secret = 'fixture-secret-value-abc123'
        self.assertNotIn(secret, json.dumps(plan.public()))
        with patch.dict(os.environ, {'DEVTOOL_TEST_SECRET':secret}):
            status, output = self.run_plan(plan)
        self.assertEqual(status,0)
        self.assertNotIn(secret,output)
        self.assertIn('[REDACTED]',output)
        for path in self.store.operations.rglob('*'):
            if path.is_file():
                self.assertNotIn(secret,path.read_text())
        with patch.dict(os.environ, {'DEVTOOL_TEST_SECRET':''}):
            with self.assertRaisesRegex(DevtoolError,'reference'):
                self.run_plan(plan)
        self.assertEqual(len(self.store.history()),1)

    def test_bounded_output_does_not_leak_split_secrets(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            output = BoundedOutput(buffer, Redactor(['opaque-fixture']), limit=24)
            output.feed(b'opaque-')
            output.feed(b'fixture\n' + b'x'*100000 + b'\n')
            output.finish()
        self.assertNotIn('opaque', buffer.getvalue())
        self.assertLessEqual(len(buffer.getvalue().encode()),24)
        self.assertTrue(output.truncated)

    def test_unterminated_line_records_truncation(self):
        plan=self.plan([[sys.executable,'-c',"import sys; sys.stdout.write('x'*40)"]])
        self.assertEqual(self.run_plan(plan,log_limit=8)[0],0)
        step=self.latest()['steps'][0]
        self.assertTrue(step['log_truncated'])

    def test_wrong_record_identity_is_rejected(self):
        self.store.prepare()
        directory,record=self.store.create({'requested':'fixture'})
        path=directory/'operation.json'
        record['id']='0'*32
        path.write_text(json.dumps(record))
        with self.assertRaisesRegex(DevtoolError,'invalid stored'):
            self.store.read(directory.name)

    def test_readonly_check_does_not_create_state(self):
        self.plan([['devtool-definitely-not-present-command']])
        with patch.dict(os.environ, {'DEVTOOL_STATE_HOME':str(self.base/'state')}), contextlib.redirect_stdout(io.StringIO()) as capture:
            self.assertEqual(main(['--project',str(self.root),'task','x','--check']),1)
            self.assertFalse(json.loads(capture.getvalue())['preflight'][0]['command_available'])
        self.assertFalse((self.base/'state').exists())

    def test_unknown_record_after_process_exit(self):
        self.store.prepare()
        directory, record = self.store.create({'requested':'fixture'})
        record.update(pid=2147483647,process_identity='missing')
        for active_status in ("RUNNING", "DRAINING", "TERMINATING"):
            with self.subTest(status=active_status):
                record["status"] = active_status
                self.store.save(record)
                self.assertEqual(self.store.read(record['id'])['status'],'INTERRUPTED_UNKNOWN')
                self.assertEqual(json.loads((directory/'operation.json').read_text())['status'], active_status)

    def test_ctrl_c_cancels_subprocess_group(self):
        self.plan([[sys.executable,'-c',"from pathlib import Path; import time; Path('started').touch(); time.sleep(30)"]])
        env = {**os.environ, 'DEVTOOL_STATE_HOME':str(self.base/'state')}
        p = subprocess.Popen([sys.executable,'-m','devtool_core','--project',str(self.root),'task','x'],
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic()+5
            while not (self.root/'started').exists() and p.poll() is None and time.monotonic()<deadline:
                time.sleep(.02)
            self.assertTrue((self.root/'started').exists())
            p.send_signal(signal.SIGINT)
            p.communicate(timeout=5)
            self.assertEqual(p.returncode,130)
            with patch.dict(os.environ, {'DEVTOOL_STATE_HOME':str(self.base/'state')}):
                record = StateStore(state_directory('demo',self.root)).history(1)[0]
            self.assertEqual(record['status'],'CANCELLED')
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()

    def test_interrupt_policy_inheritance_and_strict_validation(self):
        plan = self.plan([], {
            "interrupt_policy": "drain", "termination_grace_seconds": 9,
            "steps": [
                {"command": ["true"]},
                {"command": ["true"], "interrupt_policy": "terminate", "termination_grace_seconds": 2}
            ],
            "cleanup": [["true"]]
        })
        self.assertEqual([(s.interrupt_policy, s.termination_grace_seconds) for s in plan.steps],
                         [("drain", 9), ("terminate", 2)])
        self.assertEqual(plan.cleanup_steps["x"][0].interrupt_policy, "drain")
        self.assertEqual(plan.public()["steps"][0]["termination_grace_seconds"], 9)
        for fields in ({"interrupt_policy": "ignore"}, {"interrupt_policy": None},
                       {"termination_grace_seconds": 0}, {"termination_grace_seconds": True},
                       {"termination_grace_seconds": None}):
            with self.subTest(fields=fields), self.assertRaises(DevtoolError):
                self.plan([["true"]], fields)
            with self.subTest(step=fields), self.assertRaises(DevtoolError):
                self.plan([], {"steps": [{"command": ["true"], **fields}]})
        plain = self.plan([["true"]]).public()["steps"][0]
        self.assertNotIn("interrupt_policy", plain)
        self.assertNotIn("termination_grace_seconds", plain)

    def test_timeout_allows_long_signal_handler_and_drains_output(self):
        # Reproduce the original four-second cleanup failure. The handler also
        # writes more than a pipe buffer, which a blocking wait would deadlock.
        script = """
import signal, time
from pathlib import Path
def cleanup(signum, frame):
    print("cleanup started", flush=True)
    for _ in range(128):
        print("x"*1024, flush=True)
    time.sleep(4)
    Path("cleanup-complete").touch()
    print("cleanup completed", flush=True)
    raise SystemExit(0)
signal.signal(signal.SIGTERM, cleanup)
time.sleep(30)
"""
        plan = self.plan([[sys.executable, "-c", script]],
                         {"timeout": 1, "termination_grace_seconds": 6})
        status, output = self.run_plan(plan)
        self.assertEqual(status, 124)
        self.assertTrue((self.root / "cleanup-complete").exists())
        self.assertIn("cleanup completed", output)
        record = self.latest()
        self.assertEqual(record["status"], "TIMED_OUT")
        self.assertEqual(record["interruption"]["process_exit_code"], 0)
        self.assertFalse(record["interruption"]["forced"])

    def drain_fixture(self, *, timeout=None, finish_after=30, sig=signal.SIGINT, force=False, remote=False, finish_code=0):
        # The first child waits for a release file; no actual external target
        # or service is contacted, even when testing SSH outcome semantics.
        script = f"""
from pathlib import Path
import time
Path("started").touch()
until = time.monotonic() + {finish_after}
while not Path("release").exists() and time.monotonic() < until:
    time.sleep(.02)
Path("completed").touch()
raise SystemExit({finish_code})
"""
        commands = [[sys.executable, "-c", script], [sys.executable, "-c", "from pathlib import Path; Path('next').touch()"]]
        config = {"schema": 1, "project": {"name": "demo"}, "tasks": {"x": {
            "commands": commands, "interrupt_policy": "drain", "termination_grace_seconds": 2,
            "on_failure": [[sys.executable, "-c", "from pathlib import Path; Path('recovery').touch()"]],
            "cleanup": [[sys.executable, "-c", "from pathlib import Path; Path('cleanup').touch()"]]
        }}}
        if timeout is not None:
            config["tasks"]["x"]["timeout"] = timeout
        if remote:
            # Mock the local SSH transport executable with a harmless script.
            config["targets"] = {"lab": {"kind": "ssh", "host": "dev@example.invalid", "workdir": "/srv/demo"}}
            config["tasks"]["x"]["target"] = "lab"
            fake = self.root / "ssh"
            fake.write_text("#!/bin/sh\nexec " + __import__("shlex").join(commands[0]) + "\n")
            fake.chmod(0o700)
        self.config.write_bytes(encode_document(config))
        env = {**os.environ, "DEVTOOL_STATE_HOME": str(self.base / "state"),
               "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
        if remote:
            env["PATH"] = str(self.root) + os.pathsep + env["PATH"]
        with patch.dict(os.environ, {"DEVTOOL_STATE_HOME": env["DEVTOOL_STATE_HOME"]}):
            store = StateStore(state_directory("demo", self.root))
        process = subprocess.Popen([sys.executable, "-m", "devtool_core", "--project", str(self.root), "task", "x"],
                                   cwd=self.root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def wait_for(predicate):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and process.poll() is None:
                if predicate():
                    return
                time.sleep(.02)
            if process.poll() is not None:
                self.fail(f"fixture exited {process.returncode}: {process.communicate()[1].decode()}")
            self.fail("fixture did not reach expected state")
        try:
            wait_for(lambda: (self.root / "started").exists())
            process.send_signal(sig)
            wait_for(lambda: store.history(1)[0]["status"] == "DRAINING")
            with self.assertRaisesRegex(DevtoolError, "already locked"):
                with store.acquire(["project"]):
                    pass
            self.assertFalse((self.root / "completed").exists())
            if force:
                process.send_signal(signal.SIGINT)
            elif timeout is None:
                (self.root / "release").touch()
            process.communicate(timeout=8)
            record = store.history(1)[0]
            self.assertEqual(len(record["steps"]), 1)
            for name in ("next", "recovery", "cleanup"):
                self.assertFalse((self.root / name).exists())
            with store.acquire(["project"]):
                pass
            return process.returncode, record
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
                process.send_signal(signal.SIGINT)
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()

    def test_drain_retains_lock_and_records_known_completion(self):
        code, record = self.drain_fixture()
        self.assertEqual(code, 130)
        self.assertEqual(record["status"], "CANCELLED")
        self.assertEqual(record["interruption"]["outcome"], "known")
        self.assertEqual(record["interruption"]["process_exit_code"], 0)
        self.assertTrue((self.root / "completed").exists())

    def test_drain_second_interrupt_forces_remote_unknown(self):
        code, record = self.drain_fixture(force=True, remote=True)
        self.assertEqual(code, 130)
        self.assertEqual(record["status"], "INTERRUPTED_UNKNOWN")
        self.assertEqual(record["interruption"]["outcome"], "unknown")
        self.assertTrue(record["interruption"]["forced"])
        self.assertFalse((self.root / "completed").exists())

    def test_drain_has_explicit_timeout_even_after_sigterm(self):
        code, record = self.drain_fixture(timeout=2, sig=signal.SIGTERM)
        self.assertEqual(code, 124)
        self.assertEqual(record["status"], "TIMED_OUT")
        self.assertEqual(record["interruption"]["signal"], "SIGTERM")
        self.assertEqual(record["interruption"]["reason"], "timeout")
        self.assertFalse((self.root / "completed").exists())

    def test_drain_sigterm_records_known_nonzero_process_result(self):
        code, record = self.drain_fixture(sig=signal.SIGTERM, finish_code=7)
        self.assertEqual(code, 143)
        self.assertEqual(record["status"], "CANCELLED")
        self.assertEqual(record["interruption"]["outcome"], "known")
        self.assertEqual(record["interruption"]["process_exit_code"], 7)
        self.assertTrue((self.root / "completed").exists())
