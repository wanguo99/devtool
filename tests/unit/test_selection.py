"""CLI regressions for independent and paired selections."""
import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.cli import main
from devtool_core.config.defaults import DEVICE, PROFILE, save, snapshot
from devtool_core.model import DevtoolError


class Selection(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "output"
        devices = self.root / "configs/device"
        devices.mkdir(parents=True)
        example = Path(__file__).resolve().parents[2] / "examples/device-project.toml"
        for name in ("a", "b"):
            (self.root / f"{name}.toml").write_bytes(example.read_bytes())
            (devices / f"{name}.toml").write_text(
                '[device]\nhost="test@example.invalid"\npassword="private-canary"\n'
                '[device.account]\nkey="canary"\n[profiles.edge]\ncores=["0"]\n')
        (devices / "incompatible.toml").write_text('[device]\nhost="test@example.invalid"\n[profiles.other]\n')
        self.pair = ("--profile", "a.toml", "--device", "configs/device/a.toml")

    def run_config(self, *args, keys=None, fail=False):
        out = io.StringIO()
        stdin = io.StringIO(keys or "")
        with patch("sys.stdin", stdin), patch.object(stdin, "isatty", return_value=keys is not None), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = main(["--project", str(self.root), "config", *args])
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code != 0, fail, out.getvalue())
        self.assertNotIn("canary", out.getvalue())
        return out.getvalue()

    def test_menu_filter_and_abort(self):
        self.run_config(keys="1\n0\n")
        self.assertFalse(self.out.exists())
        output = self.run_config(keys="\n1\n2\n")
        self.assertIn("Invalid selection", output)
        self.assertNotIn("incompatible", output)
        self.assertEqual(snapshot(self.root), {PROFILE: "../a.toml", DEVICE: "../configs/device/b.toml"})
        original = snapshot(self.root)
        for keys in ("2\nq\n", "2\n", "\n\n"):
            self.run_config(keys=keys)
            self.assertEqual(snapshot(self.root), original)
        self.run_config("--device", "--profile", "b.toml", keys="1\n")
        self.assertEqual(snapshot(self.root), {PROFILE: "../b.toml", DEVICE: "../configs/device/a.toml"})

    def test_single_conflict_and_repair(self):
        self.run_config(*self.pair[2:])
        self.assertIn("Profile: (unset)", self.run_config("--show"))
        self.run_config("--profile", keys="1\n")
        self.run_config("--device", "configs/device/incompatible.toml", fail=True)
        self.assertIn("configs/device/a.toml", self.run_config("--show"))
        (self.root / "configs/device/a.toml").unlink()
        self.run_config("--show", fail=True)
        self.run_config("--device", keys="1\n")
        self.run_config("--clear")
        self.run_config("--clear")
        self.assertFalse((self.out / PROFILE).is_symlink())
        self.assertFalse((self.out / DEVICE).is_symlink())
        self.assertTrue((self.root / "configs/device/b.toml").exists())

    def test_invalid_invocations_do_not_write(self):
        for args in ((), ("--profile",), ("--device",), ("--device", ""), ("--show", "--profile"),
                     ("--profile", "a.toml", "--profile", "b.toml"), ("--clear", "--device"),
                     ("--menu",), ("--migrate",), ("a.toml",)):
            self.run_config(*args, fail=True)
        self.assertFalse(self.out.exists())

    def test_stale_writer_and_interrupted_update(self):
        old = snapshot(self.root)
        self.run_config(*self.pair)
        with self.assertRaisesRegex(DevtoolError, "changed"):
            save(self.root, old, {PROFILE: self.root / "b.toml"})
        (self.out / ".selection-pending").touch()
        self.run_config("--show", fail=True)
        self.run_config("--clear")
        self.assertEqual(snapshot(self.root), old)
        (self.out / DEVICE).write_text("keep")
        self.run_config("--clear", fail=True)
        self.run_config(*self.pair, fail=True)
        self.assertEqual((self.out / DEVICE).read_text(), "keep")

    def test_failure_on_second_link_rolls_back(self):
        self.run_config(*self.pair)
        before = snapshot(self.root)
        replace = os.replace
        calls = []

        def fail_second(src, dst):
            calls.append(dst)
            if len(calls) == 2:
                raise OSError("simulated failure")
            return replace(src, dst)

        with patch("os.replace", side_effect=fail_second):
            self.run_config("--profile", "b.toml", "--device", "configs/device/b.toml", fail=True)
        self.assertEqual(snapshot(self.root), before)
