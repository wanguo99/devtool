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

    def test_explicit_only_and_reverse_order(self):
        self.cli("config", "set", "--build", "demo")
        self.build.write_text(self.build.read_text() + """
dependencies = ["first"]
distclean_command = 'echo hello >> log'
[tasks.first]
source_dir = "."
[tasks.first.build]
build_command = "true"
distclean_command = 'echo first >> log'
[tasks.extra]
source_dir = "."
[tasks.extra.build]
build_command = "true"
clean_command = 'echo explicit >> log'
distclean_command = 'echo explicit >> log'
""")
        log = self.root / "log"
        image = self.project / "image"
        image.mkdir(parents=True)
        self.cli("build", "clean")
        self.assertFalse(log.exists())
        for action in ("clean", "distclean"):
            self.cli("build", action, "extra")
            self.assertTrue(image.exists())
        self.cli("build", "distclean", "hello")
        self.assertTrue(image.exists())
        self.cli("build", "distclean")
        self.assertFalse(image.exists())
        self.assertEqual(log.read_text().splitlines(), ["explicit", "explicit", "hello", "hello", "first"])

    def test_failed_distclean_preserves_outputs(self):
        self.cli("config", "set", "--build", "demo")
        self.build.write_text(self.build.read_text() + '\ndistclean_command = "exit 7"\n')
        image = self.project / "image"
        image.mkdir(parents=True)
        self.cli("build", "distclean", code=7)
        self.assertTrue(image.exists())
