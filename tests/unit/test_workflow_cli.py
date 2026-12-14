import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.cli import main

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/component.toml"


class WorkflowCLI(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, DEVTOOL_OUTPUT_ROOT=str(self.root / "output")))
        (self.root / "sample.toml").write_bytes(EXAMPLE.read_bytes())
        (self.root / "host.toml").write_text('[device]\nhost="test@example.invalid"\n[profiles.edge]\n')

    def invoke(self, *args, error=False):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            try:
                code = main(["--project", str(self.root), *args])
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(bool(code), error, out.getvalue())
        return out.getvalue()

    def test_help_is_project_scoped(self):
        self.assertIn("init", self.invoke("--help"))
        with patch.dict(os.environ, DEVTOOL_WORKFLOW="firmware"):
            self.assertNotIn("init", self.invoke("--help"))
        self.invoke("config", "--profile", "sample.toml", "--device", "host.toml")
        self.assertNotIn("validate", self.invoke("--help"))
        self.assertIn("server", self.invoke("build", "--help"))
        self.assertNotIn("build.web", self.invoke("build", "--help"))

    def test_preview_requires_a_real_candidate_before_connecting(self):
        with patch("devtool_core.delivery.managed.run", side_effect=AssertionError):
            for op in ("deploy", "update"):
                message = self.invoke(op, "--profile", "sample.toml", "--device", "host.toml",
                                      "--dry-run", error=True)
                self.assertIn("candidate", message)
                self.invoke(op, "--profile", "sample.toml", "--device", "host.toml",
                            "--plan-only", error=True)
        self.assertFalse((self.root / "output").exists())
