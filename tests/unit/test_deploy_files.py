"""Synthetic data trees over local rsync, with no daemon or SSH server."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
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
    for name, folder in [("defaults", "options"), ("extras", "public")]:
        package = f"packages/{name}.tar.gz"
        tasks[name] = dict(files=[{"from": name+".tar.gz", "to": package}], provides=[folder+"/"],
                           install=f'tar --skip-old-files -xzf {package} -C "$DATA_ROOT"',
                           update=f'tar -xzf {package} -C "$DATA_ROOT"',
                           clean=f'rm -rf -- "$DATA_ROOT/{folder}" && rm -f -- {package}')
    tasks["defaults"]["links"] = [{"from": "options/nested/site.conf", "to": "active/site"}]
    tasks["front"]["requires_files"] = ["public/color"]
    tasks["store"]["requires_files"] = ["active/site"]
    return data


class FileScope(unittest.TestCase):
    def test_scope_and_mount(self):
        decoded = decode(example())
        full = plan(decoded, "install")
        self.assertEqual(full.modules, ["store", "front"])
        self.assertEqual(list(full.file_tasks), ["defaults", "extras"])
        self.assertEqual(full.requires_files, {"public/color": "extras", "active/site": "defaults"})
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
        for action in ("start", "restart", "stop", "rm", "logs", "ps"):
            with self.subTest(action=action), self.assertRaisesRegex(DevtoolError, "file tasks"):
                plan(decoded, action, "extras")

    def test_invalid_fields(self):
        for source, dest in (("../x", "x"), ("", "x"), ("/tmp", "x"), ("a//", "b/"), ("a", "b/"),
                             ("a/", "b"), ("a", "x/./y"), ("a", "packages/defaults.tar.gz"), ("a", "../abs")):
            data = example()
            data["tasks"]["extras"]["files"] = [{"from": source, "to": dest}]
            with self.subTest(dest=dest, source=source), self.assertRaises(DevtoolError):
                decode(data)
        for path in ("other", "options", "options2/file", "../options/site"):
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
    def test_image_without_target(self, transport):
        self.cli("config", "set", "-b", "demo", "-d", "lab")
        self.cli("build")
        for action in ["install", "update", "clean"]:
            preview = json.loads(self.cli("deploy", action, "defaults", "--dry-run"))
            self.assertEqual(preview["file_tasks"], ["defaults"])
            self.assertEqual(preview["image_root"], None if action == "clean" else "output/demo/image")
            self.assertEqual(preview["images"], [])
            self.assertEqual(preview["services"], [])
        (self.project / "image").rename(self.project / "moved")
        (self.project / "image").symlink_to("moved")
        self.cli("deploy", "update", "defaults", "--dry-run", code=2)
        self.cli("deploy", "clean", "defaults", "--dry-run")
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
        self.data["deployment"]["root"] = str(self.root / "control")
        self.local = self.root / "image"
        self.src = self.local / "templates/nested"
        self.src.mkdir(parents=True)
        (self.src / "site.conf").write_text("base")
        self.pack()
        ssh = self.root / "ssh"
        ssh.write_text('#!/bin/sh\nshift 3; exec sh -c "$*"\n')
        ssh.chmod(0o700)
        self.inspect = Target()
        self.inspect.owner = str(self.root / "control")

        def run(*args, data=None):
            if len(args) > 1:
                return self.inspect(*args)
            return subprocess.run([getattr(self, "login_shell", "sh"), "-c", *args], input=data, text=True, capture_output=True)

        run.ssh = [str(ssh), "--", "test@host.invalid"]
        self.run_local = run

    def pack(self):
        with tarfile.open(self.local / "defaults.tar.gz", "w:gz") as archive:
            archive.add(self.src.parent, arcname="options")

    def update(self, module, action="update", expected=0):
        request = plan(decode(self.data), action, module)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(operate(self.run_local, request, action, self.local), expected)
        return output.getvalue()

    @unittest.skipUnless(shutil.which("zsh"), "requires zsh")
    def test_zsh_login_shell(self):
        self.login_shell = "zsh"
        self.update("defaults", "install")
        self.assertEqual((self.dest / "active/site").read_text(), "base")
        self.update("defaults", "clean")

    def test_plain_files(self):
        row = self.data["tasks"]["extras"]
        row.update(format="plain", files=[{"from": "templates/nested/site.conf", "to": "public/color"}],
                   install='test -f "$DATA_ROOT/public/color" || install -Dm600 public/color "$DATA_ROOT/public/color"',
                   update='install -Dm600 public/color "$DATA_ROOT/public/color"')
        self.update("extras", "install")
        path = self.dest / "public/color"
        self.assertEqual(path.read_text(), "base")
        path.write_text("edited")
        self.update("extras", "install")
        self.assertEqual(path.read_text(), "edited")
        self.update("extras")
        self.assertEqual(path.read_text(), "base")
        self.update("extras", "clean")
        self.assertFalse(path.exists())
        row["files"][0]["to"] = "outside/color"
        with self.assertRaisesRegex(DevtoolError, "outside provides"):
            decode(self.data)

    def test_lifecycle(self):
        first = self.update("defaults", "install")
        self.assertIn("文件新增 1，保留 0，覆盖 0", first)
        self.assertIn("软链接新增 1，保留 0，切换 0", first)
        unchanged = self.update("defaults")
        self.assertIn("文件新增 0，保留 1，覆盖 0", unchanged)
        self.assertIn("软链接新增 0，保留 1，切换 0", unchanged)
        self.assertNotIn("手动重启", unchanged)
        link = self.dest / "active/site"
        self.assertEqual(str(link.readlink()), "../options/nested/site.conf")
        self.assertEqual(link.read_text(), "base")
        link.write_text("manual")
        extra = self.dest / "options/extra"
        extra.write_text("keep")
        (self.src / "new file").write_text("new")
        self.pack()
        install = self.update("defaults", "install")
        self.assertIn("文件新增 1，保留 1，覆盖 0", install)
        self.assertEqual(link.read_text(), "manual")
        update = self.update("defaults")
        self.assertIn("文件新增 0，保留 1，覆盖 1", update)
        self.assertIn("手动重启", update)
        self.assertNotIn("manual", update)
        self.assertEqual(link.read_text(), "base")
        self.assertEqual(extra.read_text(), "keep")
        self.assertEqual((link.resolve().parent / "new file").read_text(), "new")
        self.data["tasks"]["defaults"]["links"][0]["from"] = "options/nested/other"
        (self.src / "other").write_text("second")
        self.pack()
        kept = self.update("defaults", "install")
        self.assertIn("保留已有链接", kept)
        self.assertIn("软链接新增 0，保留 1，切换 0", kept)
        self.assertEqual(link.read_text(), "base")
        self.data["tasks"]["defaults"]["update"] = "exit 17"
        failed = self.update("defaults", expected=17)
        self.assertNotIn("文件新增", failed)
        self.assertEqual(link.read_text(), "base")
        self.data["tasks"]["defaults"]["update"] = example()["tasks"]["defaults"]["update"]
        switched = self.update("defaults")
        self.assertIn("文件新增 0，保留 3，覆盖 0", switched)
        self.assertIn("软链接新增 0，保留 0，切换 1", switched)
        self.assertIn("手动重启", switched)
        self.assertEqual(link.read_text(), "second")
        shutil.rmtree(self.local)
        for removed in (1, 0):
            cleaned = self.update("defaults", "clean")
            self.assertIn(f"移除软链接 {removed} 个", cleaned)
            self.assertIn(str(self.dest / "options"), cleaned)
            self.assertNotIn("手动重启", cleaned)
            self.assertFalse(link.is_symlink())
            self.assertFalse(extra.exists())
        self.assertFalse(self.inspect.calls)

    def test_conflicts_and_links(self):
        link = self.src / "link"
        link.symlink_to("site.conf")
        self.pack()
        with self.assertRaises(DevtoolError):
            self.update("defaults")
        self.assertFalse(self.dest.exists())
        link.unlink()
        self.pack()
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
        with self.assertRaisesRegex(DevtoolError, "missing"):
            self.update("extras")
        with tarfile.open(self.local / "defaults.tar.gz", "w:gz") as archive:
            archive.add(self.src / "site.conf", arcname="options/../escape")
        with self.assertRaises(DevtoolError):
            self.update("defaults")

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

    def test_clean_service_scope(self):
        self.data["deployment"]["commands"]["clean"] = "true"
        self.data["tasks"]["store"]["clean"] = "echo store"

        def run(*args, data=None):
            if "{{.Config.Image}}" in args:
                return subprocess.CompletedProcess(args, 0, "unit:sample\n", "")
            return self.run_local(*args, data=data)

        with patch("devtool_core.delivery.managed_target.invoke", return_value=0) as execute:
            with contextlib.redirect_stdout(io.StringIO()):
                scope = plan(decode(self.data), "clean")
                self.assertFalse(scope.file_tasks)
                self.assertEqual(operate(run, scope, "clean"), 0)
            calls = execute.call_args_list
            self.assertEqual([c.kwargs["SERVICE"] for c in calls], ["client", "server", "setup"])
            self.assertEqual([c.kwargs["LAST_IN_MODULE"] for c in calls], [1, 0, 1])
            self.assertEqual([c.kwargs["LAST_SERVICE"] for c in calls], [0, 0, 1])
            self.assertEqual([c.args[-1] for c in calls], ["true", "echo store", "echo store"])
            self.assertEqual(calls[-1].kwargs["IMAGE"], "unit:sample")
            self.assertEqual(calls[-1].kwargs["ALL_SERVICES"], 1)
            self.assertFalse(self.dest.exists())
            execute.reset_mock()
            with contextlib.redirect_stdout(io.StringIO()):
                scope = plan(decode(self.data), "clean", "front")
                self.assertEqual(operate(run, scope, "clean"), 0)
            execute.assert_called_once()
            self.assertEqual(execute.call_args.kwargs["ALL_SERVICES"], 0)

    def test_reject_foreign_link(self):
        self.update("defaults")
        link = self.dest / "active/site"
        link.unlink()
        link.symlink_to("../../outside")
        for action in ("install", "update", "clean"):
            with self.assertRaises(DevtoolError):
                self.update("defaults", action)
        self.assertTrue(link.is_symlink())
