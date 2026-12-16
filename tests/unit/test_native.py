"""Docker argv and SSH streams with synthetic targets only."""
import json
import shlex
import subprocess
import tomllib
from unittest.mock import patch

from devtool_core.config.device import decode
from devtool_core.runtime.docker import DockerExecutor
from devtool_core.planning.device import plan
from .test_deploy_scope import SAMPLE, Target
from .test_selection import Workspace


class Native(Workspace):
    def setUp(self):
        super().setUp()
        self.target = Target()
        self.ssh = self.root / "test-ssh"
        self.target.ssh = [str(self.ssh), "--", "guest@example.invalid"]
        self.deployment = plan(decode(tomllib.loads(SAMPLE)), "logs")

    def script(self, body):
        self.ssh.write_text("#!/usr/bin/env python3\nimport os,sys,time,shlex\n"
                            "args=shlex.split(sys.argv[-1])\nkey=args[-1]\n" + body)
        self.ssh.chmod(0o700)

    def test_native_profiles_and_flags(self):
        with patch("devtool_core.cli.managed.transport", side_effect=AssertionError):
            for cmd in ("logs", "logs -n 0 -f", "logs --follow --tail 15", "logs --since 1m -t --details",
                        "rm -v -f", "start -i -a", "restart --timeout 5", "stop -s TERM -t 5"):
                act, *flags = cmd.split()
                raw = self.cli("deploy", act, "example", "-d", "lab", *flags, "--dry-run")
                self.assertEqual(json.loads(raw)["commands"], [["docker", act, *flags, "sample-demo"]])
            raw = self.cli("deploy", "ps", "-aq", "--format", "{{.Names}}", "-d", "lab", "--dry-run")
            argv, = json.loads(raw)["commands"]
            self.assertEqual(argv[:6], ["docker", "ps", "-a", "-q", "--format", "{{.Names}}"])
            self.assertTrue(argv[6].startswith("--filter=name=^/"))
            for cmd in ("logs --head 5", "logs --tail", "ps -b missing", "clean", "status", "rm typo"):
                self.cli("deploy", *cmd.split(), "-d", "lab", "--dry-run", code=2)

    def test_ssh_quoting_and_group_mapping(self):
        with patch("subprocess.Popen") as launch:
            launch.return_value.wait.return_value = 0
            options = ["--since", "x ; $HOME ' and spaces"]
            self.assertEqual(DockerExecutor(self.deployment, "logs", options).run(self.target.ssh), 0)
            self.assertEqual([shlex.split(c.args[0][-1]) for c in launch.call_args_list],
                             [["docker", "logs", *options, "demo-" + key] for key in ("setup", "server", "client")])
            selected = plan(decode(tomllib.loads(SAMPLE)), "stop", "store")
            self.assertEqual(DockerExecutor(selected, "stop", []).run(self.target.ssh), 0)
            self.assertEqual(shlex.split(launch.call_args.args[0][-1]), ["docker", "stop", "demo-setup", "demo-server"])
        self.assertFalse(self.target.calls)

    def test_original_output(self):
        self.script("""
os.write(1, key.encode()+b' private-phrase\\xffhidden-content\\n')
os.write(2, b'host.invalid\\n')
""")
        launch = subprocess.Popen
        with (self.root / "out").open("wb") as out, (self.root / "err").open("wb") as err:
            def capture(*args, **kwargs):
                return launch(*args, stdout=out, stderr=err, **kwargs)
            with patch("subprocess.Popen", side_effect=capture):
                self.assertEqual(DockerExecutor(self.deployment, "logs", []).run(self.target.ssh), 0)
        self.assertEqual((self.root / "out").read_bytes(), b"".join(
            f"demo-{key}".encode() + b" private-phrase\xffhidden-content\n"
            for key in ("setup", "server", "client")))
        self.assertEqual((self.root / "err").read_bytes(), b"host.invalid\n" * 3)

    def test_follow_reaps_all_on_interrupt(self):
        self.script("time.sleep(5)")
        children = []
        launch = subprocess.Popen

        def capture(*args, **kwargs):
            child = launch(*args, **kwargs)
            children.append(child)
            return child

        with patch("subprocess.Popen", side_effect=capture), patch("devtool_core.runtime.docker.time") as clock:
            clock.sleep.side_effect = KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                DockerExecutor(self.deployment, "logs", ["-f", "-n", "0"]).run(self.target.ssh)
        self.assertEqual(len(children), 3)
        self.assertTrue(all(child.returncode is not None for child in children))

    def test_follow_failure_closes_other_sessions(self):
        self.script("""
if key == 'demo-server': raise SystemExit(17)
time.sleep(5)
""")
        self.assertEqual(DockerExecutor(self.deployment, "logs", ["--follow"]).run(self.target.ssh), 17)
