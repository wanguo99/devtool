from devtool_core.cli.arguments import ACTIONS
from .test_selection import Workspace


class Workflow(Workspace):
    def test_grammar(self):
        for group in ACTIONS:
            self.assertIn("usage:", self.cli(group))
            self.cli(group, "bad", code=2)
        for command in ("source remove", "source remove a b", "build distclean hello",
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
