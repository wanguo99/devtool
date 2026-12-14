"""Reject invalid build tasks before running their dependencies."""
from .test_selection import Workspace


class Validation(Workspace):
    def test_invalid_commands_and_paths(self):
        original = self.build.read_text()
        for bad in ('build_command = ["echo"]', 'build_command = ""', 'build_command = 42',
                    'build_command = "true"\nclean_command = ["echo"]',
                    'commands = ["echo"]', 'build_command = "echo"\nmounts = []'):
            rows = [bad if line.startswith("build_command") else line for line in original.splitlines()]
            self.build.write_text("\n".join(rows))
            self.cli("build", "compile", "--config", "demo", code=2)
        for before, after in [('"${ROOT}"', '"../source"'), ('"hello"\nbuild_command', '"/tmp"\nbuild_command'),
                              ('from = "message"', 'from = "../bad"'), ('to = "hello/message"', 'to = "/bad"'),
                              ('from = "message"', 'from = "*/message"'), ('"hello/message"', '"*/bad"')]:
            self.build.write_text(original.replace(before, after))
            self.cli("build", "compile", "--config", "demo", code=2)
        self.assertFalse(self.output.exists())

    def test_missing_artifact_stops_dependents(self):
        self.build.write_text(self.build.read_text().replace('["hello"]', '["hello", "next"]')
                              .replace('from = "message"', 'from = "absent"') + """
[tasks.next]
source_dir = "."
[tasks.next.build]
build_command = "touch later"
""")
        self.assertIn("absent", self.cli("build", "compile", "--config", "demo", code=2))
        self.assertFalse((self.root / "later").exists())
        self.assertTrue((self.project / "build/hello/message").exists())

    def test_fixed_variables_cannot_be_overridden(self):
        for key in ("BUILD_DIR", "SOURCE_DIR", "BUILD_PROFILE", "BUILD_JOBS", "DEVTOOL_CONFIG"):
            self.build.with_name("build-baseline.toml").write_text(f'[env]\nROOT="."\n{key}="x"')
            self.cli("config", "set", "--build", "demo", code=2)
        self.assertFalse(self.output.exists())
