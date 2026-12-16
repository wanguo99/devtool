"""Public grammar and project discovery under the two-level command interface."""
import os
from pathlib import Path
import subprocess
import sys
from .test_selection import Workspace


class Commands(Workspace):
    def test_discovery_from_subdirectory(self):
        work = self.root / "nested" / "dir"
        work.mkdir(parents=True)
        env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
        subprocess.run([sys.executable, "-m", "devtool_core", "build", "--build-profile", "demo"],
                       cwd=work, env=env, check=True, capture_output=True)
        self.assertEqual((self.project / "target/hello/message").read_text(), "release\n")
        self.assertFalse((self.output / "build.toml").exists())

    def test_retired_entry_points_never_execute(self):
        self.cli("config", "set", "--build-profile", "demo")
        for command in ("exec -- true", "task hello", "hello", "build hello -- arg",
                        "build hello --profile other", "init", "plan hello",
                        "remote prepare", "_internal transport", "_internal manifest",
                        "deploy update --passwd-file missing",
                        "config set --build demo", "config clear --deploy", "build --config demo",
                        "deploy status --config lab --dry-run", "list --config demo",
                        "config set -b demo --build-profile demo", "plan exec true", "list --json"):
            with self.subTest(command=command):
                self.cli(*command.split(), code=2)
        self.assertFalse(self.project.exists())

    def test_dangling_selection_cannot_fall_back(self):
        self.output.mkdir()
        (self.output / "build.toml").symlink_to("../configs/build/old.toml")
        (self.root / "devtool.toml").write_text(self.build.read_text())
        self.cli("build", code=2)
        self.assertFalse(self.project.exists())
        self.cli("config", "set", "--build-profile", "demo")
        self.assertEqual((self.output / "build.toml").resolve(), self.build)

    def test_legacy_project_extensions_rejected_without_execution(self):
        marker = self.root / "unexpected"
        (self.root / "provider.py").write_text(f"open({str(marker)!r}, 'w').close()")
        original = self.build.read_text()
        for value in ('providers=["provider.py"]', 'backend="local"', '[commands]\nx=["echo"]',
                      '[parameters.foo]\ndefault=1', '[aliases]\na="hello"'):
            self.build.write_text(original.replace("\n\n", "\n" + value + "\n\n", 1))
            self.cli("build", "--build-profile", "demo", code=2)
        self.assertFalse(marker.exists())
        self.assertFalse(self.output.exists())
