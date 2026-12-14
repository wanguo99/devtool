"""An independent release must be approved and fully verified before connecting."""
from contextlib import redirect_stdout, redirect_stderr
import io
import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.artifacts.firmware import seal
from devtool_core.cli.application import main

if __package__:
    from .firmware_fixture import IMAGE, local_docker
else:
    from firmware_fixture import IMAGE, local_docker


class ManagedCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        host = self.root / "host.toml"
        host.write_text('[device]\nhost="test@example.invalid"\n[profiles.demo]\ncores=["1"]\n')
        host.chmod(0o600)
        self.test_only = False
        self.deployment = {
            "schema": 1, "project": "demo", "profile": "demo", "root": "/opt/demo",
            "required": {"deploy": ["maintenance"]}, "public": ["cores[0]"],
            "tasks": {"worker": {"commands": [["app", "--start"]],
                                 "container": {"container_name": "worker", "cpuset": "{{device.cores[0]}}",
                                               "network_mode": "none"}}}}
        self.seal()
        transport = patch("devtool_core.delivery.managed.run", return_value={"state": "READY"})
        self.run_remote = transport.start()
        self.addCleanup(transport.stop)

    def seal(self):
        release = "trial" if self.test_only else "normal"
        with local_docker():
            row = seal(self.root, release, firmware={"topology": "demo", "services": {"worker": "app"},
                                                    "runtime_contract": "demo-v1"},
                       deployment=self.deployment, platform="board", architecture="arm64",
                       profile_sha256="a" * 64, images={"app": IMAGE}, components={}, test_only=self.test_only)
        self.release = ["--image", "image/" + release, "--expected-root", row["manifest_sha256"]]

    def invoke(self, *arguments, error=False):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            status = main(["--project", str(self.root), *arguments, "--device", "host.toml"])
        self.assertEqual(status != 0, error, output.getvalue())
        return output.getvalue()

    def test_pinned_host_key_is_local_and_scoped_to_one_connection(self):
        wire = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(range(32))
        key = "ssh-ed25519 " + base64.b64encode(wire).decode()
        path = self.root / "host.toml"
        extra = f'port=2222\nhost_key="{key}"\npassword="canary"'
        path.write_text(path.read_text().replace("[device]", "[device]\n" + extra))
        pins = []

        def inspect_pin(*args, **kwargs):
            pin = Path(kwargs["known_hosts"])
            pins.append(pin)
            self.assertEqual(pin.read_text(), f"[example.invalid]:2222 {key}\n")
            return {"state": "READY"}

        self.run_remote.side_effect = inspect_pin
        with patch("devtool_core.cli.managed.password_session") as session:
            output = self.invoke("deploy", "--plan-only", *self.release)
            session.assert_not_called()
            for auth in ([], ["--ssh-auth", "key"]):
                output += self.invoke("status", "--instance-project", "demo", "--instance-root", "/opt/demo", *auth)
                self.assertFalse(pins[-1].exists())
            session.assert_called_once_with("test@example.invalid", "canary", port=2222, known_hosts=str(pins[0]))
        self.assertNotIn(key, output)
        self.assertNotIn("canary", output)

    def test_offline_release_and_approval(self):
        result = self.invoke("deploy", "--plan-only", *self.release)
        self.assertFalse(json.loads(result)["activation_allowed"])
        self.invoke("deploy", *self.release, error=True)
        self.invoke("deploy", "--grant", "maintenance", *self.release[:-1], "0" * 64, error=True)
        (self.root / "image/normal/sources.json").write_text("{}")
        self.invoke("deploy", *self.release, "--grant", "maintenance", error=True)
        self.run_remote.assert_not_called()

    def test_bound_process(self):
        self.invoke("deploy", *self.release, "--grant", "maintenance")
        call = self.run_remote.call_args.kwargs
        self.assertEqual(call["host"], "test@example.invalid")
        spec = call["spec"]["compose"]["services"]["worker"]
        self.assertEqual((spec["entrypoint"], spec["command"], spec["cpuset"]), (["app"], ["--start"], "1"))
        self.assertEqual(spec["image"], IMAGE)

    def test_update_binds_device_files_and_action_scope(self):
        self.deployment["files"] = {"secrets/entry": "account"}
        self.deployment["tasks"]["worker"]["container"]["volumes"] = ["./secrets/entry:/entry:ro"]
        self.test_only = True
        self.seal()
        host = self.root / "host.toml"
        with host.open("a") as stream:
            stream.write('[device.account]\nentry="first"\n')
        for action, expected in [((), "first"), (("app",), "second")]:
            if action:
                host.write_text(host.read_text().replace("first", "second"))
            output = self.invoke("update", *action, *self.release, "--allow-test-only")
            self.assertNotIn(expected, output)
            kwargs = self.run_remote.call_args.kwargs
            self.assertEqual(kwargs["partial"], bool(action))
            self.assertEqual(json.loads(kwargs["files"]["secrets/entry"]), {"entry": expected})

    def test_offline_plan_rejects_missing_private_file(self):
        self.deployment["tasks"]["worker"]["container"]["volumes"] = ["./secrets/entry:/entry:ro"]
        self.test_only = True
        self.seal()
        self.invoke("update", *self.release, "--plan-only", error=True)
        self.run_remote.assert_not_called()

    def test_scope_and_auth(self):
        self.test_only = True
        self.seal()
        self.invoke("deploy", *self.release, "--grant", "maintenance", error=True)
        self.invoke("deploy", *self.release, "--plan-only", "--grant", "maintenance", error=True)
        self.invoke("status", *self.release, error=True)
        self.run_remote.assert_not_called()

    def test_ledger_requires_address(self):
        self.invoke("status", error=True)
        self.invoke("status", "--instance-project", "demo", "--instance-root", "/opt/demo")
        self.run_remote.assert_called_once()

    def test_no_external_verifier_or_unapproved_release(self):
        with self.assertRaises(SystemExit):
            self.invoke("deploy", "--grant", "maintenance", *self.release, "--verifier", "other", error=True)
        self.invoke("deploy", "--grant", "maintenance", "--build-id", "unsealed", error=True)
        self.invoke("deploy", "--grant", "maintenance", *self.release[:-2], error=True)
        self.run_remote.assert_not_called()

    def test_approved_image_does_not_inherit_a_workspace_profile(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--project", str(self.root), "config", "--device", "host.toml"]), 0)
        (self.root / "devtool.toml").write_text("invalid project")
        with redirect_stdout(io.StringIO()) as output:
            code = main(["--project", str(self.root), "deploy", "--plan-only", *self.release])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(output.getvalue())["image_checked"])
        self.run_remote.assert_not_called()
