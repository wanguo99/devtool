import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.cli.application import main
from devtool_core.config import read_project
from devtool_core.config.selection import configuration_choices
from devtool_core.model import DevtoolError
from devtool_core.planning.device import bind


EXAMPLE = Path(__file__).resolve().parents[2] / "examples/device-project.toml"


class Devices(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = self.root / "project.toml"
        self.project.write_bytes(EXAMPLE.read_bytes())
        self.device = self.root / "host.toml"
        self.device.write_text('[device]\nhost="tester@example.invalid"\npassword="auth-canary"\n'
                               '[device.account]\nentry="file-canary"\n[profiles.edge]\ncores=["2-4"]\n')
        self.device.chmod(0o600)

    def invoke(self, *args, fail=False):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                status = main(["--project", str(self.root), *args])
            except SystemExit as exc:
                status = exc.code
        result = output.getvalue()
        self.assertNotIn("canary", result)
        self.assertEqual(status != 0, fail, result)
        return result

    def test_firmware_service_map(self):
        source = EXAMPLE.read_text()
        self.assertNotIn("firmware", read_project(self.project).device)
        for wrong in ('topology = ""', 'runtime_contract = ""', 'unknown = "value"',
                      'services.web = ""', 'services.old = "old"'):
            with self.subTest(wrong=wrong), self.assertRaises(DevtoolError):
                self.project.write_text('include = "base.toml"\n[firmware]\n' + wrong + '\n')
                (self.root / "base.toml").write_text(source)
                read_project(self.project)
        for image, valid in (("server", True), ("missing", False)):
            self.project.write_text(source + '\n[tasks."deploy.seed"]\n'
                                    'oneshot=true\ncommands=[["seed"]]\nimage_key="' + image + '"\n')
            if valid:
                self.assertIn("seed", read_project(self.project).device["tasks"])
            else:
                with self.assertRaises(DevtoolError):
                    read_project(self.project)

    def test_single_topology_and_private_selection(self):
        source = EXAMPLE.read_text().replace('"server", "--cores"', '"server", "{{firmware.topology}}", "--cores"')
        source = source.replace('= "account"', '= {from="accounts", select="choice"}')
        self.project.write_text(source)
        project = read_project(self.project)
        device = {"accounts": {"one": {"entry": "a"}, "two": {"entry": "b"}}}
        profile = {"choice": "two", "cores": ["0"]}
        graph, files = bind(project.device, device, {"edge": profile})
        self.assertEqual(graph["tasks"]["web"]["commands"][0], ["server", "edge", "--cores", "0"])
        self.assertEqual(json.loads(files["secrets/credentials.json"]), {"entry": "b"})
        for bad in ("absent", 1, None):
            with self.assertRaises(DevtoolError):
                bind(project.device, device, {"edge": dict(profile, choice=bad)})
        for old, new in (('[device]', '[device]\\nprofile = "edge"'),
                         ('image_key =', 'target = "device.web"\\nimage_key ='),
                         ('["cores[0]"]', '["cores[0]", "accounts.one.entry"]')):
            self.project.write_text(source.replace(old, new))
            with self.assertRaises(DevtoolError):
                read_project(self.project)

    def test_selection_and_binding(self):
        checked = self.invoke("device-check", "--device=host.toml", "--profile", "project.toml")
        self.assertTrue(json.loads(checked)["project_checked"])
        result = self.invoke("plan", "deploy", "--profile", "project.toml", "--device", "host.toml")
        self.assertEqual(json.loads(result)["tasks"]["web"]["commands"][0][-1], "2-4")
        self.assertNotIn("example.invalid", result)
        self.assertFalse((self.root / "output").exists())
        self.assertEqual(json.loads(self.invoke("device-check", "--device", "host.toml"))["profiles"], ["edge"])

    def test_only_approved_fields(self):
        project = read_project(self.project)
        with self.assertRaises(DevtoolError):
            bind(project.device, {"account": {}}, {"edge": {"cores": "invalid"}})
        with self.assertRaises(DevtoolError):
            bind(project.device, {"account": {}, "cores": ["0"]}, {"edge": {"cores": ["2"]}})
        for name in ("password", "account.entry", "host", "host_key", "undeclared"):
            text = EXAMPLE.read_text().replace("device.cores[0]", "device." + name)
            if name != "undeclared":
                text = text.replace('["cores[0]"]', '["' + name + '"]')
            self.project.write_text(text)
            with self.assertRaises(DevtoolError):
                read_project(self.project)

    def test_cache_source_is_explicit_and_deploy_only(self):
        flags = ("--profile", "project.toml", "--device", "host.toml")
        with patch("devtool_core.delivery.managed._call", side_effect=AssertionError("offline")):
            with patch("devtool_core.cli.managed.operate", return_value={"mode": "offline-plan"}) as operate:
                self.invoke("deploy", *flags, "--dry-run", "--cache-from", "/remote/previous")
                self.assertEqual(operate.call_args.args[0].cache_from, "/remote/previous")
            for root in ("", "/", "relative", "/root/../other", "/a//b", "host:/remote"):
                self.invoke("deploy", *flags, "--dry-run", "--cache-from", root, fail=True)
            for op in ("status", "update", "device-check"):
                self.invoke(op, *flags, "--cache-from", "/remote/previous", fail=True)

    def test_unbound_managed_commands_never_fall_back(self):
        self.invoke("plan", "deploy", "--profile", "project.toml", fail=True)
        self.invoke("plan", "deploy", "--profile", "project.toml", "--device", "host.toml")
        self.invoke("deploy", "--device", "host.toml", fail=True)
        self.invoke("validate", "--profile", "host.toml", fail=True)

    def test_unbound_export_and_mismatch(self):
        self.device.unlink()
        declaration = json.loads(self.invoke("device-export", "--profile", "project.toml"))
        self.assertIn("{{device.cores[0]}}", declaration["tasks"]["web"]["commands"][0])
        with self.assertRaises(DevtoolError):
            bind(declaration, {}, {"other": {}})

    def test_device_checkout_modes_are_preserved(self):
        for mode in (0o400, 0o600, 0o644, 0o664):
            with self.subTest(mode=mode):
                self.device.chmod(mode)
                before = self.device.stat()
                for flags in ([], ["--profile", "project.toml"]):
                    result = self.invoke("device-check", *flags, "--device", "host.toml")
                    self.assertEqual(json.loads(result)["project_checked"], bool(flags))
                self.invoke("plan", "deploy", "--profile", "project.toml", "--device", "host.toml")
                after = self.device.stat()
                self.assertEqual((after.st_mode, after.st_ctime_ns), (before.st_mode, before.st_ctime_ns))

    def test_invalid_host_key_rejected_offline(self):
        text = self.device.read_text()
        for key in ("canary", "ssh-ed25519 " + "A" * 68, "ssh-ed25519 " + "A" * 68 + "\\nextra"):
            self.device.write_text(text.replace("[device]", '[device]\nhost_key="' + key + '"'))
            self.invoke("device-check", "--device", "host.toml", fail=True)

    def test_device_input_rejections(self):
        check = ("device-check", "--device", "host.toml")
        for flags in (("--host", "tester@other"), ("--device=host.toml",), ("--ssh-auth", "key"),
                      ("--", "trailing"), ("--environment", "file")):
            self.invoke(*check, *flags, fail=True)
        self.device.chmod(0o666)
        self.invoke(*check, fail=True)
        self.device.chmod(0o644)
        alias = self.root / "alias.toml"
        alias.hardlink_to(self.device)
        self.invoke(*check, fail=True)
        alias.unlink()
        link = self.root / "link.toml"
        link.symlink_to(self.device)
        self.invoke("device-check", "--device", link.name, fail=True)
        self.device.write_text('[device]\npassword="parse-canary')
        self.invoke(*check, fail=True)

    def test_project_discovery_filter(self):
        with patch.dict(os.environ, DEVTOOL_CONFIG_DIRS="products"):
            for name in ("products", "hosts"):
                directory = self.root / "configs" / name
                directory.mkdir(parents=True)
                (directory / "p.toml").write_bytes(EXAMPLE.read_bytes())
            self.assertEqual(configuration_choices(self.root), [self.root / "configs/products/p.toml"])

    def test_service_address_binding(self):
        graph = {"profile": "demo", "tasks": {"client": ["{{device.nets[0]@2}}"]}, "public": ["nets[0]"]}
        bound, _ = bind(graph, {}, {"demo": {"nets": ["192.0.2.128/26"]}})
        self.assertEqual(bound["tasks"]["client"], ["192.0.2.130"])
        for cidr in ("192.0.2.1/26", "192.0.2.0/31", "invalid"):
            with self.assertRaises(DevtoolError):
                bind(graph, {}, {"demo": {"nets": [cidr]}})

    def test_default_selection_overrides_and_isolation(self):
        self.invoke("config", "--profile", "project.toml", "--device", "host.toml")
        self.assertTrue(json.loads(self.invoke("device-check"))["project_checked"])
        explicit = self.invoke("plan", "deploy", "--profile", "project.toml", "--device", "host.toml")
        self.assertEqual(self.invoke("plan", "deploy"), explicit)
        alternate = self.root / "alternate.toml"
        alternate.write_text(self.device.read_text().replace("2-4", "3-6"))
        self.assertIn("3-6", self.invoke("plan", "deploy", "--device", alternate.name))
        self.assertEqual(self.invoke("plan", "deploy"), explicit)
        self.invoke("device-check", "--device", "missing.toml", fail=True)
        self.invoke("device-check", "--profile", "missing.toml", fail=True)
        self.invoke("device-check", "--device", fail=True)
        self.invoke("device-check", "--profile=", fail=True)
        self.device.unlink()
        self.invoke("device-check", fail=True)
        self.invoke("device-export")
        self.invoke("validate")
        self.invoke("device-check", "--device", alternate.name)
        self.device.symlink_to(alternate)
        self.invoke("device-check", fail=True)
        self.project.unlink()
        self.invoke("device-check", "--device", alternate.name, fail=True)

    def test_lifecycle_uses_checked_defaults_and_ordinary_tasks_stay_local(self):
        self.invoke("config", "--profile", "project.toml", "--device", "host.toml")
        with patch("devtool_core.cli.managed.password_session"), \
                patch("devtool_core.delivery.managed.run", return_value={"state": "READY"}) as remote:
            self.invoke("status")
            self.assertEqual(remote.call_args.kwargs["host"], "tester@example.invalid")
            self.device.write_text(self.device.read_text().replace("profiles.edge", "profiles.other"))
            self.invoke("status", fail=True)
            remote.assert_called_once()
            (self.root / "ordinary.toml").write_text('[commands]\nstatus=["echo","local"]\n')
            self.assertIn("local", self.invoke("status", "--profile", "ordinary.toml", "--dry-run"))
            remote.assert_called_once()

    def test_forwarding_boundary_and_retired_flags(self):
        (self.root / "local.toml").write_text('[commands]\nprobe=["echo"]\n')
        flags = ("--profile", "forwarded.toml", "--device", "arg")
        plan = json.loads(self.invoke("plan", "probe", "--profile", "local.toml", "--", *flags))
        self.assertEqual(plan["steps"][0]["argv"], ["echo", *flags])
        for old in ("--device-config", "--config", "-c"):
            self.invoke("device-check", old, "host.toml", fail=True)
        self.invoke("validate", "--profile", "local.toml", "--profile", "project.toml", fail=True)
