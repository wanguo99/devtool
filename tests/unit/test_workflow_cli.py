import contextlib
import io
import json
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

    def test_build_selects_image_keys_and_includes_sealing(self):
        def plan(*args, error=False):
            return self.invoke("build", *args, "--profile", "sample.toml", "--dry-run", error=error)
        self.assertEqual(json.loads(plan())["tasks"], ["build.web", "build.image"])
        self.assertFalse(json.loads(plan("server"))["component_plan"]["partial"])
        self.assertEqual(json.loads(plan("--image-only", "server"))["tasks"], ["build.image"])
        config = self.root / "sample.toml"
        config.write_text(config.read_text().replace("[firmware.members]", '[firmware.members]\nextra = { source = "base" }')
                          + '\n[tasks."deploy.extra"]\nimage_key="extra"\ncommands=[["extra"]]\n'
                            'container={container_name="example-extra",network_mode="none"}\n')
        self.assertTrue(json.loads(plan("server"))["component_plan"]["partial"])
        for name in ("extra", "web", "all", "image"):
            self.assertIn("image key", plan(name, error=True))
        plan("--target", "server=demo", error=True)
        plan("server", "--image-only", "--reuse", "extra=path", error=True)
        self.assertFalse((self.root / "output").exists())

    def test_removed_forms_cannot_reach_project_tasks(self):
        self.invoke("config", "--profile", "sample.toml", "--device", "host.toml")
        for command in ("plan build", "task build.image", "build --check", "test", "device-export",
                        "doctor", "validate", "device-check", "reimage", "list", "candidate",
                        "clean-local", "clean-cache", "clean-images", "verify-firmware", "describe-members",
                        "clean", "clean --remote", "clean --local --remote", "clean --remote --cache --images"):
            with self.subTest(command=command):
                self.invoke(*command.split(), error=True)
        with patch("devtool_core.delivery.managed.run", return_value={}) as remote:
            for kind, op in (("instance", "clean"), ("cache", "clean-cache"), ("images", "clean-images")):
                self.invoke("clean", "--remote", "--" + kind)
                self.assertEqual(remote.call_args.args, (op,))
                self.assertFalse(remote.call_args.kwargs["apply"])
        with patch("devtool_core.cli.application.execute", return_value=0) as local:
            self.invoke("clean", "--local", "--kind", "target", "--build-id", "demo", "--local-only")
            self.assertEqual(local.call_args.args[0].steps[0].argv[1:],
                             ("--kind", "target", "--build-id", "demo", "--local-only"))
