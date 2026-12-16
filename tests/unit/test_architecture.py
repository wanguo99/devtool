"""Prevent infrastructure dependencies from creeping back into the core."""
import ast
import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

import shutil


ROOT = pathlib.Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "src" / "devtool_core"


class ArchitectureTests(unittest.TestCase):
    def test_layer_dependencies(self):
        # Each implementation area may depend only on these other areas.
        allowed = {
            "runtime": {"model"},
            "sources": {"model", "runtime"},
            "artifacts": {"model", "runtime"},
            "delivery": {"model", "runtime"},
            "planning": {"model", "runtime"},
            "config": {"model", "profile", "planning", "sources", "runtime"},
            "execution": {"model", "runtime", "artifacts"},
            "cli": {"model", "runtime", "config", "planning", "execution", "artifacts", "delivery", "sources"},
        }
        for path in PACKAGE.glob("*/*.py"):
            area = path.parent.name
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    if node.level:
                        module = importlib.util.resolve_name(
                            "." * node.level + module, f"devtool_core.{area}")
                    names = [module]
                elif isinstance(node, ast.Import):
                    names = [item.name for item in node.names]
                else:
                    continue
                for name in names:
                    if not name.startswith("devtool_core."):
                        continue
                    dependency = name.split(".")[1]
                    with self.subTest(module=str(path.relative_to(PACKAGE)), dependency=name):
                        self.assertIn(dependency, allowed[area] | {area})
                        if area == "config" and dependency == "runtime":
                            self.assertEqual(name, "devtool_core.runtime.output")

    def test_local_build_does_not_load_optional_adapters(self):
        with tempfile.TemporaryDirectory() as directory:
            shutil.copytree(ROOT / "templates/configs", pathlib.Path(directory) / "configs")
            script = """
from devtool_core.cli import main
import json, sys
code = main(["--project", sys.argv[1], "build", "--build-profile", "example"])
assert code == 0
print(json.dumps(sorted(sys.modules)))
"""
            output = subprocess.check_output(
                [sys.executable, "-c", script, directory], text=True)
            modules = json.loads(output.splitlines()[-1])
            for prefix in ("devtool_core.delivery", "devtool_core.sources.git",
                           "devtool_core.runtime.compose", "devtool_core.runtime.ssh_session",
                           "devtool_core.planning.device"):
                self.assertFalse(any(name == prefix or name.startswith(prefix + ".")
                                     for name in modules), prefix)

    def test_cli_entry_point_remains_callable_after_loading_implementation(self):
        from devtool_core.cli import main
        from devtool_core.cli.application import main as implementation
        from devtool_core.cli import main as after_import
        self.assertIs(main, after_import)
        self.assertTrue(callable(implementation))


if __name__ == "__main__":
    unittest.main()
