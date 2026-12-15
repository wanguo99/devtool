"""Read-only controller tests and simulated, isolated target operations."""
import base64
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from devtool_core.cli import main
from devtool_core.cli.managed import authorize
from devtool_core.config.device import decode
from devtool_core.delivery.managed_target import operate, transport
from devtool_core.model import DevtoolError
from devtool_core.planning.device import plan
from devtool_core.runtime.compose import OWNER, RESTRICTION

SAMPLE = r"""
[device]
host = "demo@host.invalid"
password = "private-phrase"
cpu = ["2"]
network = "192.0.2.0/28"
selector = "chosen"
records.chosen = { value = "hidden-content" }

[deployment]
project = "demo"
root = "/srv/demo"
runtime_profile = "sample"
required = { start = ["permit"], update = ["permit"], install = ["permit"] }
public = { CPU = "device.cpu[0]", IP = "device.network@4", SUBNET = "device.network" }
files = { "secrets/input.json" = { from = "device.records", select = "device.selector" } }
networks = { demo = { ipam = { config = [{ subnet = "$SUBNET" }] } } }

[tasks.all]
dependencies = ["front", "store"]
[tasks.store]
restart = "docker container restart --timeout 5"
[tasks.store.services.setup]
image = "shared"
command = "true"
oneshot = true
container = { container_name = "demo-setup", network_mode = "none" }
[tasks.store.services.server]
image = "backend"
dependencies = ["setup"]
command = "exec sleep 30"
check = "kill -0 1"
container = { container_name = "demo-server", network_mode = "none" }
[tasks.front]
restart = "docker container restart"
dependencies = ["store"]
[tasks.front.services.client]
image = "shared"
command = 'exec printf "%s" "$CPU"'
check = 'test "$(printf %s "$CPU")" = "2"'
[tasks.front.services.client.container]
container_name = "demo-client"
cpuset = "${CPU}"
environment = { CPU = "$CPU" }
volumes = ["./data/state:/state:rw", "./secrets/input.json:/input:ro"]
networks = { demo = { ipv4_address = "$IP" } }
"""


class Target:
    def __init__(self):
        self.calls = []
        self.states = {"setup": "exited", "server": "running", "client": "running"}
        self.owner = "/srv/demo"
        self.fail = None
        self.policy = {"client": "normal", "server": "normal"}

    def __call__(self, *argv):
        self.calls.append(argv)
        if argv[0] == "inspect":
            key = argv[-1].removeprefix("demo-")
            identity = str(list(self.states).index(key)) * 64
            labels = {OWNER: self.owner, RESTRICTION: self.policy.get(key), "com.docker.compose.project": "demo",
                      "com.docker.compose.service": key,
                      "com.docker.compose.project.working_dir": "/srv/demo"}
            result = " ".join(map(json.dumps, [identity, "/" + argv[-1], self.states[key], labels]))
        else:
            result = "visible cpu=2 status=201 host.invalid private-phrase hidden-content"
        return subprocess.CompletedProcess(argv, 33 if argv[-1] == self.fail else 0, result, "")


class DeployScope(unittest.TestCase):
    def setUp(self):
        self.data = tomllib.loads(SAMPLE)
        self.target = Target()

    def test_combinations_and_identities(self):
        full = plan(decode(self.data), "install")
        self.assertEqual(full.modules, ["store", "front"])
        self.assertEqual(list(full.services), ["setup", "server", "client"])
        self.assertEqual(full.document["services"]["server"]["depends_on"]["setup"]["condition"],
                         "service_completed_successfully")
        digest = "sha256:" + "a" * 64
        self.assertEqual(full.transfers({"shared": digest, "backend": digest}), {digest: "shared"})
        with self.assertRaises(DevtoolError):
            full.transfers({"shared": digest})
        part = plan(decode(self.data), "update", "front")
        self.assertEqual(part.transfers({"shared": digest}), {digest: "shared"})
        self.assertEqual(list(part.document["services"]), ["client"])
        self.assertEqual(list(plan(decode(self.data), "clean").services), ["client", "server", "setup"])
        self.assertFalse(plan(decode(self.data), "status", "store").files)

    def test_commands_and_bindings(self):
        part = plan(decode(self.data), "update", "front")
        row = part.document["services"]["client"]
        self.assertEqual(row["networks"]["demo"]["ipv4_address"], "192.0.2.4")
        self.assertEqual(row["environment"], {"CPU": "2"})
        self.assertEqual(row["entrypoint"], ["/bin/sh", "-ec"])
        self.assertNotIn("hidden-content", json.dumps(part.document))
        self.assertEqual(row["command"], ['exec printf "%s" "$$CPU"'])
        command = [*row["entrypoint"], row["command"][0].replace("$$", "$")]
        self.assertEqual(subprocess.check_output(command, env=row["environment"]), b"2")
        check = [s.replace("$$", "$") for s in row["healthcheck"]["test"][1:]]
        self.assertEqual(check, part.checks["client"])
        subprocess.run(check, env=row["environment"], check=True)

    def test_mount_changes_are_distinct_from_compose(self):
        first = plan(decode(self.data), "update")
        self.data["device"]["records"]["chosen"]["value"] = "changed"
        second = plan(decode(self.data), "update")
        self.assertEqual(first.document, second.document)
        self.assertNotEqual(first.files, second.files)

    def test_invalid_bindings_and_resource_guards(self):
        for path in ["device.records.chosen.value", "device.password", "device.host",
                     "device.network@15", "device.network@0", "device.network@16"]:
            with self.subTest(path=path), self.assertRaises(DevtoolError):
                self.data["deployment"]["public"]["IP"] = path
                plan(decode(self.data), "status")
        for before, after in [('$SUBNET', '$UNKNOWN'), ('./data/state', './data/../state'),
                              ('/input:ro', '/input:rw'), ('demo-server', 'demo-client'),
                              ('["setup"]', '["client"]'), ('["store"]', '["front"]'),
                              ('cpuset =', 'entrypoint ='), ('network_mode = "none"', 'network_mode = "host"')]:
            with self.subTest(after=after), self.assertRaises(DevtoolError):
                plan(decode(tomllib.loads(SAMPLE.replace(before, after))), "status")
        self.data = tomllib.loads(SAMPLE)
        self.data["device"]["known_networks"] = ["192.0.2.0/24"]
        with self.assertRaises(DevtoolError):
            plan(decode(self.data), "update")

    def test_mixed_stop_and_cleanup(self):
        self.assertEqual(operate(self.target, plan(decode(self.data), "stop"), "stop"), 0)
        self.assertEqual(self.target.calls[3:], [("stop", "2" * 64), ("stop", "1" * 64)])
        self.target.calls.clear()
        with self.assertRaises(DevtoolError):
            operate(self.target, plan(decode(self.data), "clean"), "clean")
        self.assertEqual({c[0] for c in self.target.calls}, {"inspect"})
        self.target.states["client"] = "exited"
        self.assertEqual(operate(self.target, plan(decode(self.data), "clean", "front"), "clean"), 0)
        self.assertEqual(self.target.calls[-1], ("rm", "2" * 64))

    def test_partial_failure_no_fallback(self):
        self.target.states["setup"] = "running"
        self.target.fail = "1" * 64
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(operate(self.target, plan(decode(self.data), "stop"), "stop"), 33)
        self.assertEqual(self.target.calls[3:], [("stop", "2" * 64), ("stop", "1" * 64)])

    def test_foreign_container(self):
        self.target.owner = "wrong"
        with self.assertRaises(DevtoolError):
            operate(self.target, plan(decode(self.data), "logs"), "logs")
        self.assertEqual(len(self.target.calls), 1)

    def test_restart_scope_and_order(self):
        full = plan(decode(self.data), "restart")
        self.assertEqual(list(full.document["services"]), ["server", "client"])
        self.assertEqual(operate(self.target, full, "restart"), 0)
        self.assertEqual([c for c in self.target.calls if c[0] != "inspect"],
                         [("restart", "--timeout", "5", "1"*64), ("restart", "2"*64)])
        self.assertNotIn("demo-setup", [c[-1] for c in self.target.calls])
        self.target.calls.clear()
        self.target.states["server"] = "exited"
        self.assertEqual(operate(self.target, full, "restart"), 0)
        self.assertEqual([c for c in self.target.calls if c[0] != "inspect"], [("restart", "2"*64)])
        self.target.calls.clear()
        self.target.states["client"] = "paused"
        self.assertEqual(operate(self.target, plan(decode(self.data), "restart", "front"), "restart"), 0)
        self.assertEqual([c[-1] for c in self.target.calls], ["demo-client"])

    def test_restart_restrictions_and_failure(self):
        full = plan(decode(self.data), "restart")
        for value in [None, "offline", "test", "other"]:
            self.target.policy["client"] = value
            with self.assertRaises(DevtoolError):
                operate(self.target, full, "restart", allow_test_only=value != "test")
        self.assertEqual({c[0] for c in self.target.calls}, {"inspect"})
        self.target.policy["client"] = "test"
        self.assertEqual(operate(self.target, full, "restart", allow_test_only=True), 0)
        self.target.calls.clear()
        self.target.fail = "1"*64
        self.assertEqual(operate(self.target, full, "restart", allow_test_only=True), 33)
        self.assertEqual([c[-1] for c in self.target.calls if c[0] == "restart"], ["1"*64])
        self.target.owner = "foreign"
        with self.assertRaises(DevtoolError):
            operate(self.target, full, "restart")

    def test_restart_changed_target(self):
        full = plan(decode(self.data), "restart")
        def changing(*argv):
            if len(self.target.calls) == 2:
                self.target.states["server"] = "exited"
            return self.target(*argv)
        with self.assertRaisesRegex(DevtoolError, "changed"):
            operate(changing, full, "restart")
        self.assertEqual({c[0] for c in self.target.calls}, {"inspect"})

    def test_restart_command_and_labels(self):
        selected = plan(decode(self.data), "restart", "front")
        for test, offline, expected in [(True, False, "test"), (False, True, "offline"), (False, False, "normal")]:
            doc = selected.render({"shared": "sha256:" + "1"*64}, test_only=test, offline_only=offline)
            self.assertEqual(doc["services"]["client"]["labels"][RESTRICTION], expected)
        for command in ["docker container restart other", "docker container restart; echo bad", "echo xyz"]:
            self.data["tasks"]["front"]["restart"] = command
            with self.assertRaises(DevtoolError):
                decode(self.data)

    def test_restrictions(self):
        for action in ("start", "install", "update"):
            for test, offline, allow in [(None, None, True), (True, False, False), (False, True, True)]:
                with self.assertRaises(DevtoolError):
                    authorize(action, ["permit"], ["permit"], test_only=test,
                              offline_only=offline, allow_test_only=allow)
            with self.assertRaises(DevtoolError):
                authorize(action, ["permit"], [], test_only=False, offline_only=False)

    def test_private_record_and_address_selection(self):
        decoded = decode(self.data)
        selected = plan(decoded, "update", "front")
        self.assertEqual(json.loads(selected.files["secrets/input.json"]), {"value": "hidden-content"})
        self.assertFalse(plan(decoded, "update", "store").files)
        self.data["device"]["selector"] = "absent"
        with self.assertRaisesRegex(DevtoolError, "private record"):
            decode(self.data)
        self.data["device"].pop("records")
        with self.assertRaises(DevtoolError):
            decode(self.data)

    def test_endpoint_rejections(self):
        for field, value in (("host", "-invalid"), ("host", "guest@a\nb"), ("port", True),
                             ("port", 65536), ("password", "secret\nextra"), ("host_key", "bad"),
                             ("host_key", "ssh-ed25519 " + "A" * 68)):
            with self.subTest(field=field), self.assertRaises(DevtoolError):
                decode({**self.data, "device": {**self.data["device"], field: value}})

    def test_scoped_pinned_transport(self):
        wire = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(range(32))
        key = "ssh-ed25519 " + base64.b64encode(wire).decode()
        self.data["device"].update(port=2222, host_key=key)
        deployment = plan(decode(self.data), "status")
        with patch("devtool_core.delivery.managed_target.password_session") as password, \
                patch("devtool_core.delivery.managed_target.subprocess.run") as remote:
            with transport(deployment.device) as command:
                pin = Path(password.call_args.kwargs["known_hosts"])
                self.assertEqual(pin.read_text(), f"[host.invalid]:2222 {key}\n")
                command("inspect", "demo-client")
                args = remote.call_args.args[0]
                self.assertIn("UserKnownHostsFile=" + str(pin), args)
                self.assertIn("StrictHostKeyChecking=yes", args)
                self.assertNotIn("private-phrase", repr(args))
            self.assertFalse(pin.exists())

    def test_device_mount_requires_grants_on_all_activation_paths(self):
        container = self.data["tasks"]["front"]["services"]["client"]["container"]
        container["volumes"] = ["/dev/example:/dev/example:rw"]
        doc = plan(decode(self.data), "install", "front").document
        self.assertFalse(doc["services"]["client"]["volumes"][0]["bind"]["create_host_path"])
        for action in ("start", "update", "install"):
            self.data["deployment"]["required"][action] = []
            with self.assertRaises(DevtoolError):
                plan(decode(self.data), "install", "front")
            self.data["deployment"]["required"][action] = ["permit"]

    def test_exact_cleanup_order_without_shared_removal(self):
        self.target.states.update(client="exited", server="exited")
        self.assertEqual(operate(self.target, plan(decode(self.data), "clean"), "clean"), 0)
        self.assertEqual(self.target.calls[3:], [("rm", str(i) * 64) for i in (2, 1, 0)])

    def test_failed_inspection_never_means_missing(self):
        self.target.fail = "demo-server"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(operate(self.target, plan(decode(self.data), "stop"), "stop"), 33)
        self.assertEqual([c[0] for c in self.target.calls], ["inspect", "inspect"])

    def test_reject_retired_schema_and_flags(self):
        for item in ({"profiles": {}}, {"firmware": {}}, {"device": {"profile": "unknown"}}):
            with self.assertRaises(DevtoolError):
                decode({**self.data, **item})
        for flag in ("--image", "--profile", "--device", "--cache-from", "--request-id"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main(["deploy", "update", "front", flag, "unknown"])

    def test_cli(self):
        with tempfile.TemporaryDirectory() as directory, patch("devtool_core.cli.managed.transport") as ssh:
            root = Path(directory)
            configs = root / "configs"
            for kind in ("deploy", "build"):
                folder = configs / kind
                folder.mkdir(parents=True)
                (folder / f"{kind}-baseline.toml").write_text("")
            (configs / "deploy/sample.toml").write_text('include = "deploy-baseline.toml"\n' + SAMPLE)
            (configs / "build/package.toml").write_text("not parsed!")
            output = root / "output"
            output.mkdir()

            def invoke(*argv, expected=0):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    result = main(["--project", directory, "deploy", *argv, "--config", "sample"])
                self.assertEqual(result, expected, err.getvalue())
                for secret in ("demo@host", "private-phrase", "hidden-content", "printf", "192.0.2."):
                    self.assertNotIn(secret, out.getvalue() + err.getvalue())
                return out.getvalue()

            sample = configs / "deploy/sample.toml"
            for mode in (0o400, 0o600, 0o644, 0o664):
                sample.chmod(mode)
                before = sample.stat()
                invoke("status", "--dry-run")
                self.assertEqual(sample.stat().st_ctime_ns, before.st_ctime_ns)
            alias = configs / "deploy/alias.toml"
            alias.symlink_to(sample)
            invoke("status", "--dry-run", expected=2)
            alias.unlink()
            invoke("start", "--allow-test-only", "--grant", "permit", expected=2)
            invoke("start", "--dry-run")
            preview = json.loads(invoke("restart", "--dry-run"))
            self.assertEqual(preview["services"], ["server", "client"])
            self.assertIsNone(preview["image_root"])
            self.assertEqual(preview["required"], ["permit"])
            invoke("restart", expected=2)
            sample.write_text(sample.read_text().replace("[deployment]", "[deployment]\noffline_only = true"))
            invoke("restart", "--grant", "permit", "--allow-test-only", expected=2)
            sample.write_text(sample.read_text().replace("offline_only = true", ""))
            invoke("update", "--dry-run", expected=2)
            (output / "build.toml").symlink_to("../configs/build/package.toml")
            invoke("update", "--dry-run", expected=2)
            (output / "package/image").mkdir(parents=True)
            for action in ("install", "update", "start", "stop", "clean", "status", "logs"):
                summary = json.loads(invoke(action, "front", "--dry-run"))
                self.assertEqual(summary["services"], ["client"])
                self.assertEqual(summary["images"], ["shared"])
                self.assertFalse(summary["activation_allowed"])
            invoke("update", "--grant", "permit", expected=2)
            ssh.assert_not_called()
            ssh.return_value.__enter__.return_value = self.target
            invoke("restart", "front", "--grant", "permit")
            self.assertEqual(self.target.calls[-2], ("restart", "2"*64))
            self.assertEqual(self.target.calls[-1][0], "inspect")
            self.target.calls.clear()
            self.assertIn("running", invoke("status", "front"))
            logs = invoke("logs", "front")
            self.assertIn("visible cpu=2 status=201", logs)
            self.assertNotIn("host.invalid", logs)
            self.assertEqual([x[0] for x in self.target.calls], ["inspect", "inspect", "logs"])
