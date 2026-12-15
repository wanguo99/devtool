from unittest.mock import patch
from .test_selection import Workspace


class Tasks(Workspace):
    def setUp(self):
        super().setUp()
        self.build.write_text("""include = "build-baseline.toml"
[tasks.all]
dependencies = ["first", "second", "image"]
[tasks.base]
source_dir = "."
build = 'test "$SOURCE_DIR" = "$BUILD_DIR" && echo "$BUILD_PROFILE $BUILD_JOBS" >> log'
clean = 'echo clean-base >> log'
[tasks.first]
source_dir = "."
dependencies = ["base"]
build_dir = "with space"
build = '''
msg="first"
echo "$msg" | tee "$BUILD_DIR/msg" >> log
'''
clean = 'echo clean-first >> log'
artifacts = [{from="msg", to="file"}]
[tasks.second]
source_dir = "."
dependencies = ["base"]
build = 'cat "$DEVTOOL_TARGET_ROOT/file" >> log'
[tasks.image]
source_dir = "."
build = 'echo image >> log'
""")
        self.cli("config", "set", "--build", "demo")

    def test_sequence(self):
        self.cli("build", "--debug", "--jobs", "3")
        self.cli("build", "image")
        self.cli("clean", "first")
        self.cli("clean")
        self.assertEqual((self.root / "log").read_text().splitlines(),
                         ["debug 3", "first", "first", "image", "image", "clean-first", "clean-first", "clean-base"])

    def test_failures(self):
        original = self.build.read_text()
        for replacement in ('["bad"]', '["first"]'):
            self.build.write_text(original.replace('["base"]', replacement))
            self.cli("build", code=2)
        self.build.write_text(original.replace('msg="first"', 'exit 17 | cat'))
        self.assertIn("first: exit 17", self.cli("build", code=17))
        self.assertFalse((self.project / "target").exists())
        self.assertEqual((self.root / "log").read_text(), "release 1\n")

    @patch("devtool_core.execution.component_build.subprocess.run")
    def test_builder(self, run):
        self.build.write_text(self.build.read_text().replace('build_dir =', 'builder_image = "sample"\nbuild_dir ='))
        run.return_value.returncode = 7
        self.cli("build", code=7)
        run.return_value.returncode = 0
        self.cli("build", code=2)
        argv = run.call_args.args[0]
        for item in ["--network=none", "--pull=never", "BUILD_DIR=/build", "SOURCE_DIR=/source",
                     str(self.root) + ":/source:ro", str(self.project / "build/with space") + ":/build:rw"]:
            self.assertIn(item, argv)
