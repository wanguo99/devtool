"""Cleanup belongs to the selected project and cannot accept arbitrary paths."""
from .test_selection import Workspace


class Cleanup(Workspace):
    def test_cleanup_selection(self):
        self.cli("config", "set", "--build", "demo")
        self.build.with_name("other.toml").write_text(self.build.read_text() + """
clean_command = 'echo "$DEVTOOL_CONFIG" > cleaned'
""")
        self.cli("build", "clean")
        self.assertFalse((self.root / "cleaned").exists())
        self.cli("build", "clean", "--config", "other")
        self.assertEqual((self.root / "cleaned").read_text().strip(), str(self.build.with_name("other.toml")))
        self.assertEqual((self.output / "build.toml").resolve(), self.build)
        self.cli("build", "distclean", "--path", str(self.root), code=2)
        self.assertTrue(self.build.exists())
