import json
from unittest.mock import patch

from devtool_core.cli.arguments import ACTIONS
from .test_selection import Workspace


class Workflow(Workspace):
    def test_grammar(self):
        for group in ACTIONS:
            self.assertIn("usage:", self.cli(group))
            self.cli(group, "bad", code=2)
        for command in ("source remove", "source remove a b", "build distclean hello other",
                        "config --profile demo", "download", "build compile --jobs 0",
                        "deploy update --image x", "build hello"):
            self.cli(*command.split(), code=2)
        self.assertFalse(self.output.exists())

    def test_deploy_image_selection(self):
        self.cli("config", "set", "--build", "demo")
        self.build.write_text("invalid")
        self.assertIn(str(self.project / "image"),
                      self.cli("deploy", "update", "--config", "lab", "--dry-run", code=2))
        self.assertFalse((self.output / "deploy.toml").exists())

    @patch("devtool_core.cli.managed.transport")
    def test_temporary_build_does_not_retarget_deploy(self, transport):
        other = self.build.with_name("another.toml")
        other.write_bytes(self.build.read_bytes())
        self.cli("config", "set", "--build", "demo", "--deploy", "lab")
        self.cli("build", "compile", "--config", "another")
        self.assertTrue((self.output / "another/target/hello/message").is_file())
        (self.project / "image").mkdir(parents=True)
        summary = json.loads(self.cli("deploy", "update", "example", "--dry-run"))
        self.assertEqual(summary["image_root"], "output/demo/image")
        self.assertFalse(summary["image_checked"])
        self.assertFalse(summary["activation_allowed"])
        self.cli("config", "clear", "--build")
        self.cli("deploy", "install", "--dry-run", code=2)
        self.cli("deploy", "status", "--dry-run")
        self.cli("deploy", "logs", "--dry-run")
        transport.assert_not_called()

    @patch("devtool_core.cli.managed.transport")
    def test_no_implicit_recovery_or_external_package(self, transport):
        self.cli("config", "set", "--build", "demo", "--deploy", "lab")
        (self.project / "image").mkdir(parents=True)
        for action in ("install", "update", "start"):
            self.cli("deploy", action, "--allow-test-only", code=2)
        for option in ("--image", "--expected-root", "--adapter-sha256", "--host"):
            self.cli("deploy", "update", option, "external", code=2)
        transport.assert_not_called()
