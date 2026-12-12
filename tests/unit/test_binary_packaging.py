"""Validate the packaging command line without invoking a daemon or fetching wheels."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class BinaryPackaging(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.builder = "sha256:" + "1" * 64
        source = Path(__file__).resolve().parents[2]
        (self.root / "scripts").mkdir()
        self.script = self.root / "scripts/build-binary.sh"
        shutil.copy2(source / "scripts/build-binary.sh", self.script)
        shutil.copytree(source / "packaging", self.root / "packaging")
        self.log = self.root / "calls"
        self.env = {**os.environ, "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
                    "FAKE_BUILDER": self.builder, "DEVTOOL_BINARY_BUILDER": ""}
        for name, body in {
            "python3": 'echo wheels >> calls',
            "docker": '''
echo "$*" >> calls
case "$1" in
    build) echo "$FAKE_BUILDER" ;;
    run)
        executable="dist/linux-$(uname -m)/devtool"
        printf '#!/bin/sh\\necho ok\\n' > "$executable"
        chmod +x "$executable"
        ;;
    *) exit 2 ;;
esac
''',
        }.items():
            command = self.root / name
            command.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
            command.chmod(0o755)

    def package(self, builder):
        return subprocess.run([self.script], cwd=self.root, capture_output=True, text=True,
                              env={**self.env, "DEVTOOL_BINARY_BUILDER": builder})

    def test_image_id_runs_without_download_build_or_pull(self):
        result = self.package(self.builder)
        self.assertEqual(result.returncode, 0, result.stderr)
        run, = self.log.read_text().splitlines()
        self.assertIn("run --rm --pull=never --network none", run)
        self.assertIn("PYTHONHASHSEED=0", run)
        self.assertIn(self.builder + " python -m PyInstaller", run)

    def test_default_builder_never_retags_another_checkout(self):
        result = self.package("")
        self.assertEqual(result.returncode, 0, result.stderr)
        wheels, build, run = self.log.read_text().splitlines()
        self.assertEqual(wheels, "wheels")
        self.assertTrue(build.startswith("build --quiet --network none "))
        self.assertNotIn("--tag", build)
        self.assertIn(self.builder + " python -m PyInstaller", run)

    def test_invalid_override_fails_before_docker(self):
        for invalid in ("builder:latest", "--other", "sha256:123", self.builder + "\nother"):
            with self.subTest(image=invalid):
                self.assertEqual(self.package(invalid).returncode, 2)
                self.assertFalse(self.log.exists())
