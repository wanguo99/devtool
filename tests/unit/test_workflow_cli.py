import json
from unittest.mock import patch

from devtool_core.cli.arguments import ACTIONS
from .test_selection import Workspace


class Workflow(Workspace):
    def test_grammar(self):
        for group, actions in ACTIONS.items():
            if not actions:
                continue
            self.assertIn("usage:", self.cli(group))
            self.cli(group, "bad", code=2)
        for command in ("source remove", "source remove a b", "distclean hello other",
                        "config --profile demo", "download", "build --jobs 0",
                        "deploy update --image x", "build hello"):
            self.cli(*command.split(), code=2)
        self.assertFalse(self.output.exists())

    def test_flat_build_actions_only(self):
        self.cli("config", "set", "--build-profile", "demo")
        for old in ("compile", "clean", "distclean"):
            self.cli("build", old, code=2)
            self.cli("build", old, "hello", code=2)
        self.assertFalse(self.project.exists())
        original = self.build.read_text()
        for field in ("build_command", "build_cmd", "clean_command", "distclean_command"):
            self.build.write_text(original + f'\n{field} = "true"\n')
            self.cli("build", code=2)
        self.build.write_text(original.replace("[tasks.all]", "[tasks.all.build]"))
        self.cli("build", code=2)
        lab = self.root / "configs/deploy/lab.toml"
        lab.write_text(lab.read_text().replace("[tasks.all]", "[tasks.all.deploy]"))
        self.cli("deploy", "status", "--deploy-profile", "lab", "--dry-run", code=2)

    def test_deploy_image_selection(self):
        self.cli("config", "set", "--build-profile", "demo")
        self.build.write_text("invalid")
        self.assertIn(str(self.project / "image"),
                      self.cli("deploy", "update", "--deploy-profile", "lab", "--dry-run", code=2))
        self.assertFalse((self.output / "deploy.toml").exists())

    @patch("devtool_core.cli.managed.transport")
    def test_temporary_build_does_not_retarget_deploy(self, transport):
        other = self.build.with_name("another.toml")
        other.write_bytes(self.build.read_bytes())
        self.cli("config", "set", "--build-profile", "demo", "--deploy-profile", "lab")
        self.cli("build", "--build-profile", "another")
        self.assertTrue((self.output / "another/target/hello/message").is_file())
        (self.project / "image").mkdir(parents=True)
        summary = json.loads(self.cli("deploy", "update", "example", "--dry-run"))
        self.assertEqual(summary["image_root"], "output/demo/image")
        self.assertFalse(summary["image_checked"])
        self.cli("config", "clear", "--build-profile")
        self.cli("deploy", "install", "--dry-run", code=2)
        self.cli("deploy", "status", "--dry-run")
        self.cli("deploy", "logs", "--dry-run")
        transport.assert_not_called()

    @patch("devtool_core.cli.managed.transport")
    def test_no_implicit_recovery_or_external_package(self, transport):
        self.cli("config", "set", "--build-profile", "demo", "--deploy-profile", "lab")
        (self.project / "image").mkdir(parents=True)
        for option in ("--image", "--expected-root", "--adapter-sha256", "--host"):
            self.cli("deploy", "update", option, "external", code=2)
        transport.assert_not_called()

    def test_profile_overrides_are_independent_and_temporary(self):
        self.build.with_name("other.toml").write_bytes(self.build.read_bytes())
        deploy = self.root / "configs/deploy/lab.toml"
        deploy.with_name("second.toml").write_bytes(deploy.read_bytes())
        for name in ("demo", "other"):
            for directory in ("image", "target"):
                (self.output / name / directory).mkdir(parents=True)
        self.cli("config", "set", "-b", "demo", "-d", "lab")
        saved = self.cli("config", "show")
        for flags, build, site in [
            ([], "demo", "lab"),
            (["-b", "other"], "other", "lab"),
            (["-d", "second"], "demo", "second"),
            (["--build-profile", "other", "--deploy-profile", "second"], "other", "second"),
        ]:
            with self.subTest(flags=flags):
                plan = json.loads(self.cli("deploy", "install", *flags, "--dry-run"))
                self.assertEqual(plan["config"], site)
                self.assertEqual(plan["image_root"], f"output/{build}/image")
                self.assertEqual(plan["target_root"], f"output/{build}/target")
                files = json.loads(self.cli("deploy", "update", "defaults", *flags, "--dry-run"))
                self.assertEqual(files["target_root"], plan["target_root"])
                self.assertIsNone(files["image_root"])
                self.assertEqual(saved, self.cli("config", "show"))
        self.cli("config", "clear", "-b", "-d")
        self.cli("deploy", "update", "-d", "lab", "-b", "other", "--dry-run")
        self.assertFalse((self.output / "deploy.toml").is_symlink())
        self.assertFalse((self.output / "build.toml").is_symlink())

    def test_wrong_or_duplicate_profile_fails_before_execution(self):
        for command in ("build -d lab", "source download -d lab", "clean -d lab", "distclean -d lab",
                        "deploy restart -b demo", "deploy status -b demo", "deploy clean -b demo",
                        "build -b demo -b demo", "deploy update -d lab --deploy-profile lab",
                        "config clear -d -d", "config set -b lab", "list -b missing", "list -d demo"):
            with self.subTest(command=command):
                self.cli(*command.split(), code=2)
        self.assertFalse(self.output.exists())

    def test_list_two_profiles_without_selections(self):
        text = self.cli("list", "-b", "demo", "-d", "lab")
        self.assertIn("hello", text)
        self.assertIn("defaults", text)
        self.assertFalse(self.output.exists())
