from unittest.mock import patch
from .test_selection import Workspace


class PostBuild(Workspace):
    def setUp(self):
        super().setUp()
        self.cli("config", "set", "-b", "demo")
        self.build.write_text("""include = "build-baseline.toml"
[tasks.all]
dependencies=["one"]
[tasks.one]
source_dir="."
build_dir="one"
build='echo original > "$BUILD_DIR/file"'
post_build='test "$DEVTOOL_OUTPUT_ROOT/build/one" = "$BUILD_DIR" && echo post >> "$BUILD_DIR/file"'
artifacts=[{from="file",to="image/shared/file"}]
[tasks.two]
source_dir="."
build_dir="two"
build='echo another > "$BUILD_DIR/file"'
artifacts=[{from="file",to="image/shared/file"}]
""")
        self.path = self.project / "image/shared/file"

    def test_failure_and_ownership(self):
        self.cli("build")
        data = self.build.read_text()
        self.cli("build", "two", code=2)
        self.build.write_text(data.replace("echo post", "exit 5; echo post"))
        self.cli("build", "one", code=5)
        self.assertEqual(self.path.read_text(), "original\npost\n")
        self.build.write_text(data.replace("shared/file", "shared/new", 1))
        self.cli("build", "one")
        self.assertFalse(self.path.exists())
        self.cli("build", "two")
        self.cli("clean", "one")
        self.assertEqual(self.path.read_text(), "another\n")

    def test_builder_then_host(self):
        self.build.write_text(self.build.read_text().replace('build_dir="one"', 'build_dir="one"\nbuilder_image="sample"'))
        with patch("devtool_core.execution.component_build._run_builder", return_value=3):
            self.cli("build", code=3)
        self.assertFalse((self.project / "build/one/file").exists())
        with patch("devtool_core.execution.component_build._run_builder", return_value=0) as builder:
            self.cli("build")
            builder.assert_called_once()
        self.assertEqual(self.path.read_text(), "post\n")

    def test_reuse_and_recovery(self):
        import json
        self.cli("build")
        inode = self.path.stat().st_ino
        self.cli("build")
        self.assertEqual(inode, self.path.stat().st_ino)
        txn = self.project / "build/.artifacts/transaction"
        old = txn / "old/image/shared/file"
        old.parent.mkdir(parents=True)
        self.path.replace(old)
        self.path.write_text("partial")
        (txn / "pending").write_text(json.dumps({"image/shared/file": True}))
        (txn / "next").touch()
        self.cli("build", "two", code=2)
        self.assertEqual(self.path.read_text(), "original\npost\n")
