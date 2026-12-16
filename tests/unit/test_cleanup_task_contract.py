"""Cleanup belongs to the selected project and cannot accept arbitrary paths."""
from .test_selection import Workspace


class Cleanup(Workspace):
    def test_cleanup_selection(self):
        self.cli("config", "set", "--build-profile", "demo")
        self.build.with_name("other.toml").write_text(self.build.read_text() + """
clean = 'echo "$DEVTOOL_CONFIG" > cleaned'
""")
        self.cli("clean")
        self.assertFalse((self.root / "cleaned").exists())
        self.cli("clean", "--build-profile", "other")
        self.assertEqual((self.root / "cleaned").read_text().strip(), str(self.build.with_name("other.toml")))
        self.assertEqual((self.output / "build.toml").resolve(), self.build)
        self.cli("distclean", "--path", str(self.root), code=2)
        self.assertTrue(self.build.exists())

    def test_explicit_only_and_reverse_order(self):
        self.cli("config", "set", "--build-profile", "demo")
        self.build.write_text(self.build.read_text() + """
dependencies = ["first"]
distclean = 'echo hello >> log'
[tasks.first]
source_dir = "."
build = "true"
distclean = 'echo first >> log'
[tasks.extra]
source_dir = "."
build = "true"
clean = 'echo explicit >> log'
distclean = 'echo explicit >> log'
""")
        log = self.root / "log"
        image = self.project / "image"
        image.mkdir(parents=True)
        self.cli("clean")
        self.assertFalse(log.exists())
        for action in ("clean", "distclean"):
            self.cli(action, "extra")
            self.assertTrue(image.exists())
        self.assertEqual(self.cli("distclean", "hello").strip(), "======== distclean-hello ========")
        self.assertTrue(image.exists())
        self.cli("distclean")
        self.assertFalse(image.exists())
        self.assertEqual(log.read_text().splitlines(), ["explicit", "explicit", "hello", "hello", "first"])

    def test_failed_distclean_preserves_outputs(self):
        self.cli("config", "set", "--build-profile", "demo")
        self.build.write_text(self.build.read_text() + '\ndistclean = "exit 7"\n')
        image = self.project / "image"
        image.mkdir(parents=True)
        self.cli("distclean", code=7)
        self.assertTrue(image.exists())
