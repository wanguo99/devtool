"""Reject invalid build tasks before running their dependencies."""
from .test_selection import Workspace


class Validation(Workspace):
    def test_invalid_commands_and_paths(self):
        original = self.build.read_text()
        for bad in ('build = ["echo"]', 'build = ""', 'build = 42',
                    'build = "true"\nclean = ["echo"]',
                    'commands = ["echo"]', 'build = "echo"\nmounts = []'):
            rows = [bad if line.startswith("build =") else line for line in original.splitlines()]
            self.build.write_text("\n".join(rows))
            self.cli("build", "--build-profile", "demo", code=2)
        for before, after in [('"${ROOT}"', '"../source"'), ('"hello"\nbuild', '"/tmp"\nbuild'),
                              ('from = "message"', 'from = "../bad"'), ('to = "hello/message"', 'to = "/bad"'),
                              ('from = "message"', 'from = "*/message"'), ('"hello/message"', '"*/bad"')]:
            self.build.write_text(original.replace(before, after))
            self.cli("build", "--build-profile", "demo", code=2)
        self.assertFalse(self.output.exists())

    def test_missing_artifact_stops_dependents(self):
        self.build.write_text(self.build.read_text().replace('["hello"]', '["hello", "next"]')
                              .replace('from = "message"', 'from = "absent"') + """
[tasks.next]
source_dir = "."
build = "touch later"
""")
        self.assertIn("absent", self.cli("build", "--build-profile", "demo", code=2))
        self.assertFalse((self.root / "later").exists())
        self.assertTrue((self.project / "build/hello/message").exists())

    def test_fixed_variables_cannot_be_overridden(self):
        for key in ("BUILD_DIR", "SOURCE_DIR", "BUILD_PROFILE", "DEVTOOL_HOST_BUILD_DIR", "DEVTOOL_CONFIG"):
            self.build.with_name("build-baseline.toml").write_text(f'[env]\nROOT="."\n{key}="x"')
            self.cli("config", "set", "--build-profile", "demo", code=2)
        self.assertFalse(self.output.exists())

    def test_invalid_job_defaults(self):
        for value in ('"0"', '"-1"', '"two"', '"1.5"', '2'):
            with self.subTest(value=value):
                self.build.with_name("build-baseline.toml").write_text(f'[env]\nROOT="."\nBUILD_JOBS={value}')
                self.assertIn("BUILD_JOBS", self.cli("build", "--build-profile", "demo", code=2))
        self.assertFalse(self.output.exists())

    def test_diagnostic_names_flat_field(self):
        self.build.write_text(self.build.read_text().replace('build_dir = "hello"', 'build_dir = "$MISSING"'))
        error = self.cli("build", "--build-profile", "demo", code=2)
        self.assertIn("tasks.hello.build_dir: undefined variable MISSING", error)
