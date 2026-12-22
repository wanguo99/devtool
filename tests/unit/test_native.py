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

    def test_compose_lifecycle(self):
        decoded = decode(tomllib.loads(SAMPLE))
        backend = ["docker", "compose", "-f", "/srv/demo/compose-store.json"]
        front = ["docker", "compose", "-f", "/srv/demo/compose-front.json"]
        start = ["start", "--wait", "--wait-timeout", "120"]
        stop = ["stop", "-t", "5"]
        expected = [[*front, *stop, "client"], [*backend, *stop, "setup", "server"],
                    [*backend, *start, "setup", "server"], [*front, *start, "client"]]
        for task in (None, "all"):
            executor = DockerExecutor.containers(plan(decoded, "restart", task), "restart", ["-t", "5"])
            self.assertEqual(executor.commands, expected)
        with patch("subprocess.Popen") as launch:
            launch.return_value.wait.side_effect = [0, 0, 1]
            self.assertEqual(executor.run(self.target.ssh), 1)
            self.assertEqual(launch.call_count, 3)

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
            for cmd in ("logs --head 5", "logs --tail", "ps -b missing", "clean -b demo", "status", "rm typo"):
                self.cli("deploy", *cmd.split(), "-d", "lab", "--dry-run", code=2)

    def test_start_requests_a_pty_only_for_interactive_terminal_input(self):
        with patch("devtool_core.cli.managed.transport") as transport, patch("subprocess.Popen") as launch:
            transport.return_value.__enter__.return_value = self.target
            launch.return_value.wait.return_value = 0
            for flags, tty, request in (("-ai --detach-keys ctrl-x,ctrl-y", True, True),
                                        ("--interactive", True, True), ("-ai", False, False),
                                        ("-a", True, False), ("", True, False)):
                with self.subTest(flags=flags, tty=tty), patch("os.isatty", return_value=tty):
                    self.cli("deploy", "start", "example", *flags.split(), "-d", "lab")
                    program, *args, command = launch.call_args.args[0]
                    expected = ["-t"] if request else []
                    self.assertEqual([program, *args], [str(self.ssh), *expected, "--", "guest@example.invalid"])
                    self.assertIsNone(launch.call_args.kwargs["stdin"])
                    self.assertEqual(shlex.split(command)[-1], "sample-demo" if flags else "demo")
                    if "--detach-keys" in flags:
                        self.assertEqual(shlex.split(command)[2:-1], ["-a", "-i", "--detach-keys", "ctrl-x,ctrl-y"])

    def test_link_options_rejected_before_ssh(self):
        with patch("devtool_core.cli.managed.transport", side_effect=AssertionError):
            for flag in ("-l", "--link", "-fl"):
                self.cli("deploy", "rm", "example", flag, "-d", "lab", code=2)
            self.assertNotIn("--link", self.cli("help", "deploy", "rm"))
            raw = self.cli("deploy", "ps", "-l", "-d", "lab", "--dry-run")
            self.assertEqual(json.loads(raw)["commands"][0][:3], ["docker", "ps", "-l"])

    def test_image_listing_with_and_without_task(self):
        def preview(*args):
            return json.loads(self.cli("deploy", "images", *args, "-d", "lab", "--dry-run"))["commands"]
        with patch("devtool_core.cli.managed.transport", side_effect=AssertionError):
            self.assertEqual(preview(), [["docker", "images"]])
            self.assertEqual(preview("example", "-aq"), [["docker", "images", "-a", "-q", "demo"]])
            self.assertEqual(preview("other:1", "--digests", "--no-trunc"),
                             [["docker", "images", "--digests", "--no-trunc", "other:1"]])
            options = ["--tree", "--filter", "dangling=true", "--format", "{{.Repository}} {{.ID}}"]
            self.assertEqual(preview(*options), [["docker", "images", *options]])
            folder = self.root / "configs/deploy"
            (folder / "lab.toml").write_text('include = "deploy-baseline.toml"\n' + SAMPLE.replace(
                "[deployment]", '[deployment]\nimage_prefix = "local/sample-"'))
            (folder / "deploy-baseline.toml").write_text("")
            self.assertEqual(preview("front"), [["docker", "images", "local/sample-shared"]])
            self.assertEqual(preview("all"), [["docker", "images", "--filter=reference=local/sample-shared",
                                               "--filter=reference=local/sample-backend"]])

    def test_rmi_requires_explicit_native_targets(self):
        with patch("devtool_core.cli.managed.transport", side_effect=AssertionError):
            for command in ("rmi", "rmi -f", "rmi -- --force", "images defaults", "images -b demo"):
                self.cli("deploy", *command.split(), "-d", "lab", "--dry-run", code=2)
            refs = ["0123456789ab", "localhost:5000/team/demo:build1", "example"]
            options = ["--no-prune", "--platform", "linux/arm64", "-f"]
            raw = self.cli("deploy", "rmi", *options, *refs, "-d", "lab", "--dry-run")
            self.assertEqual(json.loads(raw)["commands"], [["docker", "rmi", *options, *refs]])

    def test_image_ssh_quoting_and_exit_status(self):
        with patch("devtool_core.cli.managed.transport") as ssh, patch("subprocess.Popen") as launch:
            ssh.return_value.__enter__.return_value = self.target
            launch.return_value.wait.return_value = 17
            for action, args in (("images", ["--format", "{{.Tag}} ; echo $HOME"]), ("rmi", ["demo:1", "demo:2"])):
                self.cli("deploy", action, "-d", "lab", *args, code=17)
                self.assertEqual(shlex.split(launch.call_args.args[0][-1]), ["docker", action, *args])

    def test_ssh_quoting_and_group_mapping(self):
        with patch("subprocess.Popen") as launch:
            launch.return_value.wait.return_value = 0
            options = ["--since", "x ; $HOME ' and spaces"]
            self.assertEqual(DockerExecutor.containers(self.deployment, "logs", options).run(self.target.ssh), 0)
            self.assertEqual([shlex.split(c.args[0][-1]) for c in launch.call_args_list],
                             [["docker", "logs", *options, "demo-" + key] for key in ("setup", "server", "client")])
            selected = plan(decode(tomllib.loads(SAMPLE)), "stop", "store")
            self.assertEqual(DockerExecutor.containers(selected, "stop", []).run(self.target.ssh), 0)
            self.assertEqual(shlex.split(launch.call_args.args[0][-1]), ["docker", "compose", "-f", "/srv/demo/compose-store.json", "stop", "setup", "server"])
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
                self.assertEqual(DockerExecutor.containers(self.deployment, "logs", []).run(self.target.ssh), 0)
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
                DockerExecutor.containers(self.deployment, "logs", ["-f", "-n", "0"]).run(self.target.ssh)
        self.assertEqual(len(children), 3)
        self.assertTrue(all(child.returncode is not None for child in children))

    def test_follow_failure_closes_other_sessions(self):
        self.script("""
if key == 'demo-server': raise SystemExit(17)
time.sleep(5)
""")
        self.assertEqual(DockerExecutor.containers(self.deployment, "logs", ["--follow"]).run(self.target.ssh), 17)

    def test_since_start_preview_and_conflicts(self):
        with patch("devtool_core.cli.managed.transport", side_effect=AssertionError):
            args = ("deploy", "logs", "-d", "lab", "--dry-run")
            raw = self.cli(*args, "--since-start", "-f", "-n", "10", "example")
            command, = json.loads(raw)["commands"]
            self.assertIn("{{.State.StartedAt}}", command[2])
            self.assertEqual(command[4:], ["sample-demo", "-f", "-n", "10"])
            for flags in [("--since", "10m", "--since-start"), ("--since-start", "--since=10m")]:
                self.cli(*args, *flags, code=2)

    def test_since_start_resolves_each_remote_generation(self):
        self.script("""
os.environ["PATH"] = os.path.dirname(sys.argv[0]) + os.pathsep + os.environ["PATH"]
os.execvp(args[0], args)
""")
        docker = self.root / "docker"
        docker.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
root = Path(__file__).parent
if sys.argv[1] == 'inspect':
    assert sys.argv[2:5] == ['--type', 'container', '--format']
    name = sys.argv[-1]
    if (root / 'missing').exists(): sys.exit(19)
    if name == 'demo-setup': print('setup 0001-01-01T00:00:00Z')
    elif name == 'demo-server': print('server-id 2026-01-01T00:00:00.123456789Z')
    elif name == 'demo-client': print('client-id 2026-01-02T00:00:00+08:00')
    else: sys.exit(20)
else:
    assert sys.argv[1] == 'logs'
    (root / sys.argv[-1]).write_text(json.dumps(sys.argv[2:-1]))
""")
        docker.chmod(0o700)
        for flags in ([], ["-f", "-t", "--tail", "5", "--until", "10m"]):
            executor = DockerExecutor.containers(self.deployment, "logs", flags, since_start=True)
            self.assertEqual(executor.run(self.target.ssh), 0)
            self.assertFalse((self.root / "setup").exists())
            for key, stamp in [("server-id", "2026-01-01T00:00:00.123456789Z"),
                               ("client-id", "2026-01-02T00:00:00+08:00")]:
                self.assertEqual(json.loads((self.root / key).read_text()), ["--since", stamp, *flags])
        (self.root / "missing").touch()
        self.assertEqual(executor.run(self.target.ssh), 19)
