"""A conflict can suggest a manual switch, never initiate one."""
import json
import subprocess
from unittest.mock import patch

from .test_selection import Workspace


class Conflict(Workspace):
    def setUp(self):
        super().setUp()
        self.folder = self.root / "configs/deploy"
        self.original = (self.folder / "lab.toml").read_text()
        (self.folder / "next.toml").write_text(self.original.replace('project = "demo"', 'project = "next"'))
        self.labels = {"com.docker.compose.project": "demo",
                       "com.docker.compose.project.working_dir": "/var/tmp/demo",
                       "com.docker.compose.service": "demo"}
        self.command = ['exec ./serve "$MODE"']
        self.cli("config", "set", "--deploy-profile", "next")
        self.cli("config", "set", "-b", "demo")
        (self.project / "image").mkdir(parents=True)
        self.calls = []

    def remote(self, *args):
        self.calls.append(args[0])
        identity = "a" * 64
        if args[0] == "ls":
            data = identity
        elif args[0] == "inspect" and args[-1] == "sample-demo":
            data = " ".join(map(json.dumps, [identity, "/sample-demo", "running", self.labels]))
        elif args[0] == "inspect" and args[-1] == identity:
            data = "\t".join(map(json.dumps, ["/sample-demo", self.labels, self.command]))
        else:
            self.fail("unexpected operation")
        return subprocess.CompletedProcess(args, 0, data, "")

    def conflict(self, *args):
        with patch("devtool_core.cli.managed.transport") as ssh:
            ssh.return_value.__enter__.return_value = self.remote
            text = self.cli("deploy", *(args or ("update", "example")), code=2)
            ssh.assert_called_once()
        self.assertEqual((self.output / "deploy.toml").readlink().stem, "next")
        self.assertNotIn("exec ./serve", text)
        return text

    def test_reinstall_hint_keeps_temporary_build(self):
        text = self.conflict("update", "example", "-b", "demo")
        self.assertIn("./devtool deploy install --deploy-profile next --build-profile demo", text)

    def test_unique_match_by_device_and_command(self):
        (self.folder / "other.toml").write_text(self.original.replace("example.invalid", "other.invalid"))
        (self.folder / "variant.toml").write_text(self.original.replace("./serve", "./another"))
        text = self.conflict()
        self.assertEqual(self.calls, ["inspect", "ls", "inspect"])
        self.assertIn("当前配置    next", text)
        self.assertIn("现场匹配    lab", text)
        self.assertIn("./devtool deploy ps -a --deploy-profile lab", text)
        self.assertIn("./devtool deploy stop --deploy-profile lab &&\n./devtool deploy rm --deploy-profile lab &&\n"
                      "./devtool deploy install --deploy-profile next --build-profile demo", text)

    def test_duplicate_or_changed_instances_never_suggest_cleaning(self):
        (self.folder / "duplicate.toml").write_text(self.original)
        self.assertNotIn("deploy rm", self.conflict())
        self.command = ["another command"]
        self.assertNotIn("deploy stop", self.conflict())
        self.labels.pop("com.docker.compose.project.working_dir")
        self.assertNotIn("deploy install", self.conflict())
        self.labels.clear()
        self.calls.clear()
        self.assertIn("缺少标签", self.conflict())
        self.assertEqual(self.calls, ["inspect"])
