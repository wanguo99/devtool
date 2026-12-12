"""No external targets. Verify both trust inputs before opening a session."""
from contextlib import redirect_stdout, redirect_stderr
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.cli.application import main


class ManagedCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        exe = self.root / "verifier"
        exe.write_text('#!/bin/sh\ncat "$2/manifest.json"\n')
        exe.chmod(0o700)
        host = self.root / "host.toml"
        host.write_text('[device]\nhost="test@example.invalid"\n[profiles.demo]\ncores=["1"]\n')
        host.chmod(0o600)
        (self.root / "bundle").mkdir()
        self.path = self.root / "bundle/manifest.json"
        self.options = ["--image", "bundle", "--verifier", "verifier",
                        "--verifier-sha256", hashlib.sha256(exe.read_bytes()).hexdigest()]
        self.doc = dict(schema=2, release_id="trial", architecture="arm64", fixture=False, test_only=False,
                        services={"worker": "app"}, images={"app": {"config_digest": "sha256:" + "1"*64}},
                        compatibility={}, deploy={
                            "project": "demo", "profile": "demo", "root": "/opt/demo",
                            "required": {"deploy": ["maintenance"]}, "public": ["cores[0]"],
                            "tasks": {"worker": {"commands": [["app", "--start"]],
                            "container": {"container_name": "worker", "cpuset": "{{device.cores[0]}}",
                                          "network_mode": "none"}}}})
        self.seal()
        transport = patch("devtool_core.delivery.managed.run", return_value={"state": "READY"})
        self.run_remote = transport.start()
        self.addCleanup(transport.stop)

    def seal(self):
        raw = json.dumps(self.doc).encode()
        self.path.write_bytes(raw)
        self.release = [*self.options, "--expected-root", hashlib.sha256(raw).hexdigest()]

    def invoke(self, *arguments, error=False):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            status = main(["--project", str(self.root), "--device-config", "host.toml", *arguments])
        self.assertEqual(status != 0, error, output.getvalue())
        return output.getvalue()

    def test_offline_release_and_approval(self):
        result = self.invoke("deploy", "--plan-only", *self.release)
        self.assertFalse(json.loads(result)["activation_allowed"])
        self.invoke("deploy", *self.release, error=True)
        self.invoke("deploy", "--grant", "maintenance", *self.release[:-1], "0" * 64, error=True)
        (self.root / "verifier").write_text("#!/bin/false")
        self.invoke("deploy", *self.release, "--grant", "maintenance", error=True)
        self.run_remote.assert_not_called()

    def test_bound_process(self):
        self.invoke("deploy", *self.release, "--grant", "maintenance")
        call = self.run_remote.call_args.kwargs
        self.assertEqual(call["host"], "test@example.invalid")
        spec = call["spec"]["compose"]["services"]["worker"]
        self.assertEqual((spec["entrypoint"], spec["command"], spec["cpuset"]), (["app"], ["--start"], "1"))
        self.assertEqual(spec["image"], "sha256:" + "1"*64)

    def test_scope_and_auth(self):
        self.doc["test_only"] = True
        self.seal()
        self.invoke("deploy", *self.release, "--grant", "maintenance", error=True)
        self.invoke("deploy", *self.release, "--plan-only", "--grant", "maintenance", error=True)
        self.invoke("status", *self.release, error=True)
        self.run_remote.assert_not_called()

    def test_ledger_requires_address(self):
        self.invoke("status", error=True)
        self.invoke("status", "--instance-project", "demo", "--instance-root", "/opt/demo")
        self.run_remote.assert_called_once()

    def test_project_verifier_identity(self):
        project = self.root / "project.toml"
        example = (Path(__file__).resolve().parents[2] / "examples/device-project.toml").read_text()
        project.write_text(example.replace("[project]", '[project]\nverifier="verifier"\nverifier_sha256="'
                                           + self.options[-1] + '"'))
        self.invoke("-c", "project.toml", "deploy", *self.release, error=True)
        self.invoke("-c", "project.toml", "deploy", "--build-id", "unsealed", error=True)
        self.run_remote.assert_not_called()
