"""Exercise process control independently of the retired operation ledger."""
import contextlib
import io
import os
import signal
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.artifacts import describe
from devtool_core.model import DevtoolError, Step
from devtool_core.execution.process import BoundedOutput, StepInterrupted, run_step
from devtool_core.execution.secrets import Redactor


class Operations(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / "project"
        self.root.mkdir()

    def invoke(self, script, *, limit=4096, secrets=(), **options):
        step = Step("test", 1, (sys.executable, "-c", script), self.root, **options)
        self.buffer = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return run_step(step, self.buffer, Redactor(secrets), limit)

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

    def test_truncation(self):
        self.assertEqual(self.invoke("print('x'*40, end='')", limit=8), (0, True))

    def test_secret_redaction_and_missing_reference(self):
        secret = "fixture-secret-value-abc123"
        options = {"secret_env": {"APP_PASSWORD": "DEVTOOL_TEST_SECRET"}, "secrets": [secret]}
        script = "import os;print(os.environ['APP_PASSWORD'])"
        with patch.dict(os.environ, DEVTOOL_TEST_SECRET=secret):
            self.assertEqual(self.invoke(script, **options), (0, False))
        self.assertNotIn(secret, self.buffer.getvalue())
        self.assertIn("[REDACTED]", self.buffer.getvalue())
        with patch.dict(os.environ, DEVTOOL_TEST_SECRET=""), self.assertRaises(DevtoolError):
            self.invoke(script, **options)

    def test_timeout_terminates_and_drains(self):
        script = """
import signal, time
def cleanup(*args):
    print("x"*100000, flush=True)
    open("done", "w").close()
    raise SystemExit(0)
signal.signal(signal.SIGTERM, cleanup)
time.sleep(10)
"""
        with self.assertRaises(StepInterrupted) as exc:
            self.invoke(script, timeout=1)
        self.assertEqual(exc.exception.exit_code, 124)
        self.assertEqual(exc.exception.details["process_exit_code"], 0)
        self.assertFalse(exc.exception.details["forced"])
        self.assertTrue((self.root / "done").is_file())

    def test_draining_and_forcing(self):
        for requests, expected in (([signal.SIGTERM], "known"), ([signal.SIGINT, signal.SIGINT], "unknown")):
            with self.subTest(requests=requests), patch(
                    "devtool_core.execution.process.interruption_requests",
                    return_value=contextlib.nullcontext(requests)), self.assertRaises(StepInterrupted) as exc:
                self.invoke("raise SystemExit(7)", interrupt_policy="drain")
            self.assertEqual(exc.exception.details["outcome"], expected)
            self.assertEqual(exc.exception.details["forced"], len(requests) == 2)
            self.assertEqual(exc.exception.exit_code, 128 + requests[0])
