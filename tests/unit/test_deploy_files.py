"""Synthetic data trees over local rsync, with no daemon or SSH server."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from devtool_core.config.device import decode
from devtool_core.delivery.file_sync import prepare_mounts
from devtool_core.delivery.managed_target import operate
from devtool_core.model import DevtoolError
from devtool_core.planning.device import plan
from .test_deploy_scope import SAMPLE, Target
from .test_selection import Workspace


def example():
    data = tomllib.loads(SAMPLE)
    tasks = data["tasks"]
    tasks["defaults"] = {"files": [{"from": "templates/", "to": "options/"}]}
    tasks["extras"] = {"files": [{"from": "theme", "to": "public/color"}]}
    tasks["front"]["requires_files"] = ["public/color"]
    tasks["store"]["requires_files"] = ["options/nested/site.conf"]
    return data


class FileScope(unittest.TestCase):
    def test_scope_and_mount(self):
        decoded = decode(example())
        full = plan(decoded, "install")
        self.assertEqual(full.modules, ["store", "front"])
        self.assertEqual(list(full.file_tasks), ["defaults", "extras"])
        self.assertEqual(full.requires_files, {"public/color": "extras", "options/nested/site.conf": "defaults"})
        self.assertEqual(full.document["services"]["client"]["volumes"][0],
                         {"type": "bind", "source": "/srv/demo-data/state", "target": "/state",
                          "read_only": False, "bind": {"create_host_path": False}})
        front = plan(decoded, "install", "front")
        self.assertEqual(list(front.file_tasks), ["extras"])
        self.assertEqual(front.requires_files, {"public/color": "extras"})
        self.assertEqual(plan(decoded, "update").file_tasks, {})
        self.assertEqual(plan(decoded, "restart").requires_files, {})
        only = plan(decoded, "update", "defaults")
        self.assertEqual(list(only.file_tasks), ["defaults"])
        self.assertEqual(only.modules, ["defaults"])
        self.assertFalse(only.services or only.files or only.requires_files)
        for action in ("start", "restart", "stop", "clean", "logs", "status", "install"):
            with self.subTest(action=action), self.assertRaisesRegex(DevtoolError, "deploy update"):
                plan(decoded, action, "extras")

    def test_invalid_fields(self):
        for source, dest in (("../x", "x"), ("", "x"), ("/tmp", "x"), ("a//", "b/"), ("a", "b/"),
                             ("a/", "b"), ("a", "x/./y"), ("a", "options/nested"), ("a", "../abs")):
            data = example()
            data["tasks"]["extras"]["files"] = [{"from": source, "to": dest}]
            with self.subTest(dest=dest, source=source), self.assertRaises(DevtoolError):
                decode(data)
        for path in ("other", "public/color/extra", "options", "options2/file", "../options/site"):
            data = example()
            data["tasks"]["front"]["requires_files"] = [path]
            with self.subTest(path=path), self.assertRaises(DevtoolError):
                plan(decode(data), "update")
        for root in ("/", "relative", "/var/../tmp", "/srv/demo/sub", "/srv", "/a//b"):
            data = example()
            data["deployment"]["data_root"] = root
            with self.subTest(root=root), self.assertRaises(DevtoolError):
                decode(data)
        data = example()
        data["tasks"]["defaults"]["services"] = {}
        with self.assertRaises(DevtoolError):
            decode(data)


class FilePreview(Workspace):
    @patch("devtool_core.cli.managed.transport")
    def test_target_without_image(self, transport):
        lab = self.root / "configs/deploy/lab.toml"
        (lab.parent / "deploy-baseline.toml").write_text("")
        lab.write_text('include = "deploy-baseline.toml"\n' + SAMPLE +
                       '\n[tasks.defaults]\nfiles = [{from = "hello/", to = "options/"}]\n')
        self.cli("config", "set", "--build", "demo", "--deploy", "lab")
        self.cli("build")
        preview = json.loads(self.cli("deploy", "update", "defaults", "--dry-run"))
        self.assertEqual(preview["file_tasks"], ["defaults"])
        self.assertEqual(preview["target_root"], "output/demo/target")
        self.assertIsNone(preview["image_root"])
        self.assertEqual(preview["images"], [])
        self.assertEqual(preview["services"], [])
        self.assertFalse((self.project / "image").exists())
        (self.project / "target").rename(self.project / "moved")
        (self.project / "target").symlink_to("moved")
        self.cli("deploy", "update", "defaults", "--dry-run", code=2)
        transport.assert_not_called()


@unittest.skipUnless(shutil.which("rsync"), "requires rsync")
class FileOperations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = example()
        self.dest = self.root / "data"
        self.data["deployment"]["data_root"] = str(self.dest)
        self.local = self.root / "some target"
        self.src = self.local / "templates/nested"
        self.src.mkdir(parents=True)
        (self.src / "site.conf").write_text("base")
        (self.local / "theme").write_text("new")
        ssh = self.root / "ssh"
        ssh.write_text('#!/bin/sh\nshift 3; exec sh -c "$*"\n')
        ssh.chmod(0o700)
        self.inspect = Target()

        def run(*args, data=None):
            if len(args) > 1:
                return self.inspect(*args)
            return subprocess.run(["sh", "-c", *args], input=data, text=True, capture_output=True)

        run.ssh = [str(ssh), "--", "test@host.invalid"]
        self.run_local = run

    def update(self, module):
        request = plan(decode(self.data), "update", module)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(operate(self.run_local, request, "update", target_root=self.local), 0)
        return output.getvalue()

    def test_missing_only(self):
        self.assertIn("1 file added", self.update("defaults"))
        self.assertFalse((self.dest / "public").exists())
        remote = self.dest / "options/nested/site.conf"
        remote.write_text("site")
        remote.chmod(0o600)
        original = remote.stat()
        extra = remote.with_name("extra")
        extra.write_text("local")
        (self.src / "site.conf").write_text("upstream")
        (self.src / "new file").write_text("new")
        remote.parent.chmod(0o750)
        self.assertIn("1 file added", self.update("defaults"))
        self.assertIn("0 files added", self.update("defaults"))
        self.assertEqual(remote.read_text(), "site")
        self.assertEqual(remote.stat().st_ctime_ns, original.st_ctime_ns)
        self.assertEqual(remote.parent.stat().st_mode & 0o777, 0o750)
        self.assertEqual(remote.with_name("new file").read_text(), "new")
        self.assertEqual(extra.read_text(), "local")
        self.assertIn("1 file added", self.update("extras"))
        single = self.dest / "public/color"
        single.write_text("")
        self.assertIn("0 files added", self.update("extras"))
        self.assertEqual(single.read_text(), "")
        self.assertFalse(self.inspect.calls)

    def test_shared_root_two_projects(self):
        self.update("defaults")
        site = self.dest / "options/nested/site.conf"
        site.write_text("first")
        self.data["deployment"].update(project="second", root=str(self.root / "another"))
        self.assertIn("0 files added", self.update("defaults"))
        self.assertEqual(site.read_text(), "first")

    def test_conflicts_and_links(self):
        link = self.src / "link"
        link.symlink_to("site.conf")
        with self.assertRaises(DevtoolError):
            self.update("defaults")
        self.assertFalse(self.dest.exists())
        link.unlink()
        nested = self.dest / "options/nested"
        nested.parent.mkdir(parents=True)
        nested.symlink_to(self.src)
        with self.assertRaises(DevtoolError):
            self.update("defaults")
        nested.unlink()
        nested.mkdir()
        (nested / "site.conf").mkdir()
        with self.assertRaises(DevtoolError):
            self.update("defaults")
        (self.local / "theme").unlink()
        with self.assertRaisesRegex(DevtoolError, "missing"):
            self.update("extras")
        (self.dest / "public").symlink_to(self.src)
        (self.local / "theme").touch()
        with self.assertRaises(DevtoolError):
            self.update("extras")
        self.assertFalse((self.src / "color").exists())

    def test_mount_creation(self):
        selected = plan(decode(self.data), "update", "front")
        prepare_mounts(self.run_local, selected)
        state = self.dest / "state"
        self.assertEqual(state.stat().st_mode & 0o777, 0o700)
        state.chmod(0o750)
        prepare_mounts(self.run_local, selected)
        self.assertEqual(state.stat().st_mode & 0o777, 0o750)

    def test_service_update_preflight(self):
        with patch("devtool_core.delivery.managed_target.prepare", return_value=0) as prepare:
            with self.assertRaisesRegex(DevtoolError, "deploy update defaults"):
                self.update(None)
            self.assertFalse(self.dest.exists())
            self.update("defaults")
            with self.assertRaisesRegex(DevtoolError, "deploy update extras"):
                self.update(None)
            prepare.assert_not_called()
            self.assertEqual({c[0] for c in self.inspect.calls}, {"inspect"})
            with patch("devtool_core.delivery.managed_target.invoke", return_value=0):
                self.update("store")
            prepare.assert_called_once()
