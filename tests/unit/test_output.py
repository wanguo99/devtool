from pathlib import Path
from devtool_core.artifacts.collect import collect
from devtool_core.model import DevtoolError
from .test_selection import Workspace


class Output(Workspace):
    def test_boundaries(self):
        self.cli("config", "set", "--build-profile", "demo")
        self.build.with_name("other.toml").write_text(self.build.read_text())
        self.cli("build", "--build-profile", "other")
        self.cli("build")
        image = self.project / "image"
        self.assertTrue((image / "options.tar.gz").is_file())
        self.assertEqual({p.name for p in self.project.iterdir()}, {"build", "target", "image"})
        self.cli("distclean")
        self.assertFalse(image.exists())
        self.assertTrue((self.output / "other/target/hello/message").is_file())
        (self.project / "build").mkdir()
        (self.project / "target").symlink_to(self.root)
        self.cli("distclean", code=2)
        self.assertTrue((self.project / "build").exists())
        self.assertTrue(self.build.exists())

    def test_collect(self):
        source = self.root / "lib"
        source.mkdir()
        (source / "lib.so.1").touch(mode=0o755)
        (source / "lib.so").symlink_to("lib.so.1")
        mapping = [(Path("lib"), Path("dest")), (Path("lib/lib*"), Path("other"))]
        collect(self.root, self.output, mapping, set())
        self.assertTrue((self.output / "dest/lib.so").is_symlink())
        self.assertTrue((self.output / "other/lib.so.1").stat().st_mode & 0o111)
        (self.output / "dest/old").touch()
        for bad in [mapping * 2, [(Path("none*"), Path("dest"))], [(Path("lib/lib.so"), Path("broken"))]]:
            with self.assertRaises(DevtoolError):
                collect(self.root, self.output, bad, set())
        self.assertTrue((self.output / "dest/old").exists())
        (source / "bad").symlink_to("../configs/build/demo.toml")
        with self.assertRaises(DevtoolError):
            collect(self.root, self.output, mapping, set())
