"""Read-only command guidance and task discovery."""
from unittest.mock import patch

from devtool_core.cli.arguments import ACTIONS
from .test_selection import Workspace


class Listing(Workspace):
    def test_help_uses_the_command_parser_without_reading_configs(self):
        self.build.write_text("invalid")
        with patch("devtool_core.cli.workflow.catalog", side_effect=AssertionError):
            for topic in [(), ("help",), ("list",), ("build",), ("deploy", "update"), ("config", "set")]:
                self.assertEqual(self.cli("help", *topic), self.cli(*topic, "--help"))
            self.cli("help", "deploy", "missing", code=2)
            self.cli("help", "build", "hello", code=2)
        self.assertFalse(self.output.exists())

    def test_no_selection_and_bad_inputs(self):
        self.assertIn("config set", self.cli("list"))
        for invocation in ("list build", "list deploy", "list unexpected", "list build -d lab",
                           "list deploy -b demo", "list source --build-profile missing"):
            self.cli(*invocation.split(), code=2)
        self.assertFalse(self.output.exists())

    def test_build_dependency_order_groups_and_explicit_tasks(self):
        self.build.write_text("""include = "build-baseline.toml"
[tasks.all]
dependencies = ["tool", "base"]
[tasks.export]
build = "exit 1"
distclean = "true"
[tasks.tool]
dependencies = ["base"]
build = "false"
clean = "true"
[tasks.base]
build = "false"
[tasks.bundle]
dependencies = ["export"]
""")
        output = self.cli("list", "build", "--build-profile", "demo")
        rows = [line.split() for line in output.splitlines() if line.startswith(("base", "tool", "export"))]
        self.assertEqual(rows, [["base", "是", "否", "否"], ["tool", "是", "是", "否"],
                                ["export", "否", "否", "是"]])
        self.assertIn("bundle", output)
        self.assertNotIn("source", output)
        self.assertFalse(self.output.exists())

    def test_full_list_is_local_and_keeps_data_private(self):
        self.build.write_text(self.build.read_text() + """
[tasks.docs.source]
url = "https://example.invalid/repo"
branch = "main"
default = false
[tasks.runtime.source]
type = "docker"
url = "example.invalid/runtime@sha256:%s"
platform = "linux/amd64"
""" % ("0" * 64))
        deploy = self.root / "configs/deploy/lab.toml"
        deploy.write_text(deploy.read_text().replace("[device]", '[device]\npassword = "never-print-me"'))
        self.cli("config", "set", "--build-profile", "demo", "--deploy-profile", "lab")
        with patch("subprocess.Popen", side_effect=AssertionError), patch("devtool_core.cli.managed.transport") as ssh:
            text = self.cli("list")
            ssh.assert_not_called()
        for scope in ("source", "build", "deploy"):
            self.assertIn(f"======== {scope} ========", text)
        self.assertRegex(text, r"docs\s+git\s+否")
        self.assertRegex(text, r"runtime\s+docker\s+是")
        self.assertRegex(text, r"defaults\s+配置\s+update\n")
        self.assertIn(" ".join(ACTIONS["deploy"]), text)
        for private in ("never-print-me", "example.invalid", "exec ./serve", "docker compose", "BUILD_PROFILE"):
            self.assertNotIn(private, text)
        self.assertFalse(self.project.exists())

    def test_scope_and_temporary_config_do_not_select_or_load_other_entries(self):
        self.cli("config", "set", "--build-profile", "demo")
        self.assertNotIn("======== deploy", self.cli("list"))
        self.cli("config", "set", "--deploy-profile", "lab")
        before = self.cli("config", "show")
        self.build.with_name("other.toml").write_text(self.build.read_text().replace("hello", "another"))
        self.build.write_text("invalid")
        self.assertIn("example", self.cli("list", "deploy"))
        self.assertIn("another", self.cli("list", "build", "--build-profile", "other"))
        self.assertNotIn("another", self.cli("list", "source", "--build-profile", "other"))
        self.assertEqual(before, self.cli("config", "show"))

    def test_only_available_deploy_actions_and_persistent_services(self):
        deploy = self.root / "configs/deploy/lab.toml"
        deploy.with_name("deploy-baseline.toml").write_text('[deployment.commands]\nstart="a"\nupdate="b"\n')
        deploy.write_text(deploy.read_text().replace("[tasks.example]", '[tasks.example]\nlogs="c"')
                          .replace('image = "demo"', 'image = "demo"\noneshot = true'))
        text = self.cli("list", "deploy", "--deploy-profile", "lab")
        self.assertRegex(text, r"example\s+服务\s+logs\n")
        self.assertRegex(text, r"defaults\s+配置\s+update\n")
        self.assertFalse(self.output.exists())
