import io
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from devtool_core.cli import main
from devtool_core.config.loader import load
from devtool_core.config.parameters import expand
from devtool_core.model import DevtoolError


class Workspace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="sample project ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copytree(Path(__file__).resolve().parents[2] / "examples/basic/configs", self.root / "configs")
        self.build = self.root / "configs/build/demo.toml"
        self.output = self.root / "output"
        self.project = self.output / "demo"

    def cli(self, *args, code=0):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            try:
                actual = main(["--project", str(self.root), *args])
            except SystemExit as exc:
                actual = exc.code
            self.assertEqual(actual, code, err.getvalue())
            return out.getvalue() + err.getvalue()


class Selection(Workspace):
    def test_selection_and_clear(self):
        self.assertIn("(unset)", self.cli("config", "show"))
        self.assertFalse(self.output.exists())
        with patch("builtins.input", side_effect=["1", "1"]):
            self.cli("config", "set")
        link = self.output / "build.toml"
        self.assertEqual(str(link.readlink()), "../configs/build/demo.toml")
        self.assertIn(str(self.project / "image"), self.cli("config", "show"))
        self.cli("config", "clear", "--build-profile")
        self.assertFalse(link.exists())
        self.assertTrue((self.output / "deploy.toml").exists())
        with patch("builtins.input", side_effect=["1", "0"]):
            self.cli("config", "set", code=130)
        self.assertFalse(link.exists())
        link.write_text("file")
        self.cli("config", "clear", code=2)
        self.assertEqual(link.read_text(), "file")
        self.assertTrue((self.output / "deploy.toml").exists())

    def test_invalid(self):
        for name in ["build-baseline", "../demo", "missing"]:
            self.cli("config", "set", "--build-profile", name, code=2)
        other = self.root / "configs/deploy/demo.toml"
        other.touch()
        self.assertIn("duplicate", self.cli("config", "set", "--build-profile", "demo", code=2))
        other.unlink()
        baseline = self.build.with_name("build-baseline.toml")
        for data in ['include="demo.toml"', '[tasks.hello]\nsource_dir="."']:
            baseline.write_text(data)
            self.cli("config", "set", "--build-profile", "demo", code=2)
        self.assertFalse(self.output.exists())

    def test_variables(self):
        self.assertEqual(expand("$X/${X}", {"X": "$Y"}, "path"), "$Y/$Y")
        for item in ("$HOME", "${X:-4}", "{{X}}", "$(true)"):
            with self.assertRaisesRegex(DevtoolError, "path"):
                expand(item, {}, "path")
        config = load(self.root, self.build)
        self.assertEqual(config.tasks["hello"].source_dir, Path("."))
        self.assertIn("$BUILD_PROFILE", config.tasks["hello"].build)
