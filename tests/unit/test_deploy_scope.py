"""Read-only controller tests and simulated, isolated target operations."""
import base64
import contextlib
import io
import json
from pathlib import Path
import shlex
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from devtool_core.cli import main
from devtool_core.config.device import decode
from devtool_core.delivery.managed_target import operate, transport
from devtool_core.model import DevtoolError
from devtool_core.planning.device import plan
from devtool_core.runtime.compose import OWNER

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
data_root = "/srv/demo-data"
runtime_profile = "sample"
commands = { stop = "stop", clean = "clean", start = "start", logs = "logs", status = "status", update = "update", install = "install" }
public = { DATA = "deployment.data_root", CPU = "device.cpu[0]", IP = "device.network@4", SUBNET = "device.network" }
files = { "secrets/input.json" = { from = "device.records", select = "device.selector" } }
networks = { demo = { ipam = { config = [{ subnet = "$SUBNET" }] } } }

[tasks.all]
dependencies = ["front", "store"]
[tasks.store]
restart = 'docker compose restart --no-deps -t 5 "$SERVICE"'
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
restart = "restart"
dependencies = ["store"]
[tasks.front.services.client]
image = "shared"
command = 'exec printf "%s" "$CPU"'
check = 'test "$(printf %s "$CPU")" = "2"'
[tasks.front.services.client.container]
container_name = "demo-client"
cpuset = "${CPU}"
environment = { CPU = "$CPU" }
volumes = ["${DATA}/state:/state:rw", "./secrets/input.json:/input:ro"]
networks = { demo = { ipv4_address = "$IP" } }
"""


class Target:
    def __init__(self):
        self.calls = []
        self.states = {"setup": "exited", "server": "running", "client": "running"}
        self.owner = "/srv/demo"
        self.fail = None

    def __call__(self, *argv):
        if len(argv) == 1:
            parts = shlex.split(argv[0])
            env = dict(item.split("=", 1) for item in parts if "=" in item)
            argv = (env["ACTION"], env["SERVICE"], parts[-1])
        self.calls.append(argv)
        if argv[0] == "inspect":
            key = argv[-1].removeprefix("demo-")
            identity = str(list(self.states).index(key)) * 64
            labels = {OWNER: self.owner, "com.docker.compose.project": "demo",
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
        self.assertEqual(row["healthcheck"]["start_period"], "10s")
        self.assertEqual(row["healthcheck"]["start_interval"], "1s")
        self.assertEqual(row["healthcheck"]["interval"], "5s")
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
        for before, after in [('$SUBNET', '$UNKNOWN'), ('${DATA}/state', './data/../state'),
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
        self.assertEqual([x[1] for x in self.target.calls if x[0] == "stop"], ["client", "server"])
        with self.assertRaises(DevtoolError):
            operate(self.target, plan(decode(self.data), "clean"), "clean")

    def test_partial_failure_no_fallback(self):
        self.target.fail = "stop"
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(operate(self.target, plan(decode(self.data), "stop"), "stop"), 33)
        self.assertIn("未执行    server", out.getvalue())
        self.assertEqual([x[1] for x in self.target.calls if x[0] == "stop"], ["client"])

    def test_foreign_container(self):
        self.target.owner = "wrong"
        with self.assertRaisesRegex(DevtoolError, r"不匹配项 +归属目录$"):
            operate(self.target, plan(decode(self.data), "logs"), "logs")
        self.assertEqual(len(self.target.calls), 1)

    def test_conflict_explains_identity_and_stops_before_commands(self):
        deployment = plan(decode(self.data), "status")
        labels = {OWNER: "/srv/other", "com.docker.compose.project": "other",
                  "com.docker.compose.service": "setup", "com.docker.compose.project.working_dir": "/srv/other",
                  "unrelated": "private-phrase"}

        def conflict(metadata, identity="a" * 64):
            def run(*args):
                self.assertEqual(args[0], "inspect")
                result = " ".join(map(json.dumps, [identity, "/demo-setup", "exited", metadata]))
                return subprocess.CompletedProcess(args, 0, result, "")

            with self.assertRaises(DevtoolError) as caught:
                operate(run, deployment, "status")
            message = str(caught.exception)
            for private in ("demo@host.invalid", "private-phrase", "hidden-content", "unrelated"):
                self.assertNotIn(private, message)
            return message

        message = conflict(labels)
        for text in ("目标设备    host.invalid", "预期项目    demo", "实际项目    other",
                     "冲突容器    demo-setup", "项目、归属目录、工作目录"):
            self.assertIn(text, message)
        self.assertIn("缺少标签    项目、服务、归属目录、工作目录", conflict(None))
        self.assertIn("标签值无效", conflict({**labels, "com.docker.compose.project": "other\nforged"}))
        self.assertIn("[redacted]", conflict({**labels, "com.docker.compose.project": "hidden-content"}))
        self.assertIn("项目、服务", conflict({**labels, "com.docker.compose.service": "another"}))
        self.assertIn("无法确认容器", conflict(labels, "bad-id"))
        self.assertIn("无法确认容器", conflict([]))

    def test_restart_scope_and_order(self):
        full = plan(decode(self.data), "restart")
        self.assertEqual(list(full.document["services"]), ["server", "client"])
        self.assertEqual(operate(self.target, full, "restart"), 0)
        self.assertEqual([c for c in self.target.calls if c[0] != "inspect"],
                         [("restart", "server", 'docker compose restart --no-deps -t 5 "$SERVICE"'),
                          ("restart", "client", "restart")])
        self.target.calls.clear()
        self.target.states["server"] = "exited"
        self.assertEqual(operate(self.target, full, "restart"), 0)
        self.assertEqual([c[1] for c in self.target.calls if c[0] == "restart"], ["client"])

    def test_restart_recovers_only_after_selected_dependency_restart(self):
        def restart(run, deployment, command, **env):
            key = env["SERVICE"]
            if key == "server":
                self.target.states["client"] = "exited"
            if key == "client":
                self.assertEqual(env["STATE"], "running")
                self.target.states[key] = "running"
            return 0

        with patch("devtool_core.delivery.managed_target.invoke", side_effect=restart), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(operate(self.target, plan(decode(self.data), "restart"), "restart"), 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[:-1], ["[成功] server", "[成功] client"])
        self.assertIn("重启完成，成功 2，跳过 0", lines[-1])

    def test_restart_reports_dependency_exit_only_on_failure(self):
        for code in (33, 0):
            self.target = Target()

            def restart(run, deployment, command, **env):
                if env["SERVICE"] == "server":
                    self.target.states["client"] = "exited"
                    return 0
                return code

            full = plan(decode(self.data), "restart")
            with self.subTest(code=code), patch("devtool_core.delivery.managed_target.invoke", side_effect=restart), \
                 contextlib.redirect_stdout(io.StringIO()) as out:
                if code:
                    self.assertEqual(operate(self.target, full, "restart"), code)
                    self.assertIn("client 依赖服务重启后退出，恢复失败（退出码 33）", out.getvalue())
                else:
                    with self.assertRaisesRegex(DevtoolError, "client .*恢复失败.*exited"):
                        operate(self.target, full, "restart")
                self.assertNotIn("[成功] client", out.getvalue())
                self.assertNotIn("重启完成", out.getvalue())

    def test_restart_rejects_skipped_dependency_or_replaced_container(self):
        for replaced in (False, True):
            self.target = Target()
            if not replaced:
                self.target.states["server"] = "exited"

            def changed(*args):
                if replaced and len(args) == 1:
                    self.target.states = dict(reversed(self.target.states.items()))
                    self.target.states["client"] = "exited"
                if not replaced and len(self.target.calls) == 2:
                    self.target.states["client"] = "exited"
                return self.target(*args)

            with self.subTest(replaced=replaced), self.assertRaisesRegex(DevtoolError, "client: container changed"):
                operate(changed, plan(decode(self.data), "restart"), "restart")
            self.assertFalse(any(c[:2] == ("restart", "client") for c in self.target.calls))

    def test_restart_changed_target(self):
        full = plan(decode(self.data), "restart")
        def changing(*argv):
            if len(self.target.calls) == 2:
                self.target.states["server"] = "exited"
            return self.target(*argv)
        with self.assertRaisesRegex(DevtoolError, "changed"):
            operate(changing, full, "restart")
        self.assertEqual({c[0] for c in self.target.calls}, {"inspect"})

    def test_no_command_no_mutation(self):
        del self.data["tasks"]["front"]["restart"]
        with self.assertRaisesRegex(DevtoolError, "missing restart"):
            operate(self.target, plan(decode(self.data), "restart", "front"), "restart")
        self.assertFalse(self.target.calls)

    def test_update_restores_client_after_dependency_exit(self):
        def update(run, deployment, command, **env):
            key = env["SERVICE"]
            if key == "server":
                self.target.states["client"] = "exited"
            if key == "client":
                self.assertEqual(env["STATE"], "running")
                self.target.states[key] = "running"
            return 0

        full = plan(decode(self.data), "update")
        with patch("devtool_core.delivery.managed_target.prepare", return_value=0), \
             patch("devtool_core.delivery.managed_target.invoke", side_effect=update), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(operate(self.target, full, "update"), 0)
        self.assertNotIn("[恢复]", out.getvalue())
        self.assertEqual(out.getvalue().count("[成功] client"), 1)
        self.assertEqual(self.target.states["client"], "running")

    def test_update_rejects_unrelated_exit_and_changed_identity(self):
        for scope, replace in (("front", False), (None, True)):
            def changed(*args):
                result = self.target(*args)
                if len(args) == 1 and "SERVICE=server " in args[0]:
                    self.target.states["client"] = "exited"
                    if replace:
                        self.target.states = dict(reversed(self.target.states.items()))
                return result

            self.target = Target()
            def transfer(*args):
                if scope:
                    self.target.states["client"] = "exited"
                return 0

            with self.subTest(scope=scope), patch("devtool_core.delivery.managed_target.prepare", transfer):
                with self.assertRaisesRegex(DevtoolError, "client: container changed"):
                    operate(changed, plan(decode(self.data), "update", scope), "update")

    def test_update_preserves_stopped_in_mixed_module(self):
        self.target.states["client"] = "exited"
        with patch("devtool_core.delivery.managed_target.prepare", return_value=0):
            self.assertEqual(operate(self.target, plan(decode(self.data), "update"), "update"), 0)
            self.assertEqual([x[1] for x in self.target.calls if x[0] == "update"], ["setup", "server", "client"])
            self.target.states["client"] = "paused"
            with self.assertRaisesRegex(DevtoolError, "cannot preserve"):
                operate(self.target, plan(decode(self.data), "update"), "update")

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

    def test_missing_is_distinct_from_inspection_failure(self):
        def missing(*args):
            return subprocess.CompletedProcess(args, 1, "", "Error: No such container: demo-client")
        for action in ("stop", "clean", "status", "logs"):
            self.assertEqual(operate(missing, plan(decode(self.data), action, "front"), action), 0)
        for action in ("update", "start", "restart"):
            with self.assertRaisesRegex(DevtoolError, "not installed"):
                operate(missing, plan(decode(self.data), action, "front"), action)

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

    def test_device_mount_does_not_create_host_path(self):
        container = self.data["tasks"]["front"]["services"]["client"]["container"]
        container["volumes"] = ["/dev/example:/dev/example:rw"]
        doc = plan(decode(self.data), "install", "front").document
        self.assertFalse(doc["services"]["client"]["volumes"][0]["bind"]["create_host_path"])

    def test_exact_cleanup_order_without_shared_removal(self):
        self.target.states.update(client="exited", server="exited")
        self.assertEqual(operate(self.target, plan(decode(self.data), "clean"), "clean"), 0)
        self.assertEqual([c[1] for c in self.target.calls if c[0] == "clean"], ["client", "server", "setup"])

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
                    result = main(["--project", directory, "deploy", *argv, "--deploy-profile", "sample"])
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
            invoke("start", "--dry-run")
            preview = json.loads(invoke("restart", "--dry-run"))
            self.assertEqual(preview["services"], ["server", "client"])
            self.assertIsNone(preview["image_root"])
            invoke("update", "--dry-run", expected=2)
            (output / "build.toml").symlink_to("../configs/build/package.toml")
            invoke("update", "--dry-run", expected=2)
            (output / "package/image").mkdir(parents=True)
            for action in ("install", "update", "start", "stop", "clean", "status", "logs"):
                summary = json.loads(invoke(action, "front", "--dry-run"))
                self.assertEqual(summary["services"], ["client"])
                self.assertEqual(summary["images"], ["shared"])
            ssh.assert_not_called()
            ssh.return_value.__enter__.return_value = self.target
            invoke("restart", "front")
            self.assertEqual(self.target.calls[-2], ("restart", "client", "restart"))
            self.assertEqual(self.target.calls[-1][0], "inspect")
            self.target.calls.clear()
            self.assertIn("client: status OK", invoke("status", "front"))
            logs = invoke("logs", "front")
            self.assertIn("visible cpu=2 status=201", logs)
            self.assertNotIn("host.invalid", logs)
            self.assertEqual([x[0] for x in self.target.calls], ["inspect", "status", "inspect", "logs"])
