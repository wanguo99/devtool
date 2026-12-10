"""Project TOML inheritance and prepared-workspace round trips."""

from pathlib import Path
import tempfile
import unittest

from devtool_core.config import read_project
from devtool_core.delivery.bootstrap import bundle, decode_bundle, digest
from devtool_core.model import DevtoolError
from devtool_core.profile import profile_digest, read_profile


class Profiles(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.base = self.root / "base.toml"
        self.base.write_text(
            '[tasks.a]\nbuild_commands = [["echo", "base"]]\n'
            '[tasks.a.source]\nurl = "https://example.invalid/a.git"\nbranch = "main"\n'
            '[tasks.b]\nbuild_commands = [["echo", "b"]]\n'
        )
        self.selected = self.root / "configs/variant.toml"
        self.selected.parent.mkdir()
        self.selected.write_text(
            'include = "../base.toml"\n[tasks.a]\nbuild_commands = [["echo", "variant"]]\n'
            '[tasks.a.source]\nbranch = "variant"\n[tasks.c]\nbuild_commands = [["echo", "c"]]\n'
        )

    def test_overlay_keeps_source_and_execution_order(self):
        profile = read_profile(self.selected, root=self.root)
        self.assertEqual(list(profile.document["tasks"]), ["a", "b", "c"])
        self.assertEqual(profile.document["tasks"]["a"]["source"],
                         {"url": "https://example.invalid/a.git", "branch": "variant"})
        self.assertEqual(profile.document["tasks"]["a"]["build_commands"], [["echo", "variant"]])
        self.assertEqual(read_project(self.selected, root=self.root).tasks["build.all"].dependencies,
                         ("build.a", "build.b", "build.c"))

    def test_digest_covers_effective_inheritance(self):
        original = profile_digest(read_profile(self.selected, root=self.root).document)
        self.base.write_text("# Comment\n" + self.base.read_text())
        self.assertEqual(profile_digest(read_profile(self.selected, root=self.root).document), original)
        self.base.write_text(self.base.read_text().replace('"echo", "b"', '"echo", "changed"'))
        self.assertNotEqual(profile_digest(read_profile(self.selected, root=self.root).document), original)

    def test_rejects_external_missing_and_nested_includes(self):
        for relative in ("../missing.toml", "../../external.toml", "variant.toml", "/base.toml"):
            with self.subTest(relative=relative), self.assertRaises(DevtoolError):
                self.selected.write_text(f'include = "{relative}"\n')
                read_profile(self.selected, root=self.root)
        self.selected.write_text('include = "../base.toml"\n')
        self.base.write_text('include = "third.toml"\n')
        with self.assertRaisesRegex(DevtoolError, "standalone"):
            read_profile(self.selected, root=self.root)

    def test_remote_bundle_has_resolved_default_and_original_profiles(self):
        data = bundle(self.root, self.selected, ())
        files = decode_bundle(data, digest(data))
        self.assertEqual(set(files), {"devtool.toml", "base.toml", "configs/variant.toml"})
        default = self.root / "devtool.toml"
        default.write_bytes(files["devtool.toml"][0])
        self.assertEqual(read_profile(default).document, read_profile(self.selected, root=self.root).document)
