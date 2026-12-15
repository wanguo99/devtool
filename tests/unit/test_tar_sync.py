"""Exercise actual rsync against its own receiver over a local stand-in for SSH."""
import contextlib
import io
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from devtool_core.delivery.tar_sync import sync_images
from devtool_core.model import DevtoolError


@unittest.skipUnless(shutil.which("rsync"), "requires rsync")
class TarSyncTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ssh = self.root / "ssh"
        self.ssh.write_text("""#!/bin/sh
set -eu
case "$1" in
  --) [ "$2" = user@host.invalid ]; shift 2 ;;
  -l) [ "$2" = user ] && [ "$3" = host.invalid ]; shift 3 ;;
  *) exit 98 ;;
esac
exec sh -c "$*"
""")
        self.ssh.chmod(0o700)
        self.source = self.root / "app.tar"
        self.target = self.root / "remote" / "image" / "app.tar"
        self.source.write_bytes(os.urandom(1024 * 1024))

    def sync(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            sync_images([str(self.ssh), "--", "user@host.invalid"],
                        str(self.root / "remote"), {"app": self.source})
        return output.getvalue()

    def test_delta_same_size_and_timestamp(self):
        self.sync()
        before = self.source.stat()
        with self.source.open("r+b") as stream:
            stream.write(b"changed")
        os.utime(self.source, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertRegex(self.sync(), r"Matched data: 10\d{5} bytes")
        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())
        self.assertIn("0 to sync, 1 unchanged", self.sync())

    def test_reordered_blobs_reuse_original_basis(self):
        self.sync()
        old = self.source.read_bytes()
        self.source.write_bytes(old[524288:] + old[:524288])
        self.assertIn("Literal data: 0 bytes", self.sync())
        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())

    def test_interrupted_update_reuses_prefix_and_previous_suffix(self):
        self.sync()
        data = os.urandom(262144) + self.source.read_bytes()[262144:]
        self.source.write_bytes(data)
        partial = self.target.parent / ".partial" / self.target.name
        partial.write_bytes(data[:131072])
        self.assertIn("Literal data: 131072 bytes", self.sync())
        self.assertEqual(self.target.read_bytes(), data)

    def test_resume(self):
        partial = self.target.parent / ".partial" / self.target.name
        partial.parent.mkdir(parents=True)
        partial.write_bytes(self.source.read_bytes()[:512 * 1024])
        self.assertRegex(self.sync(), r"Matched data: 52\d{4} bytes")
        self.assertFalse(partial.exists())
        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())

    def test_verification_failure_preserves_old_tar(self):
        self.sync()
        previous = self.target.read_bytes()
        self.source.write_bytes(b"new")
        partial = self.target.parent / ".partial" / self.target.name
        original = self.ssh.read_text()
        corrupt = f'case "$*" in *sha256sum*"mv -f app.tar"*) echo changed > "{partial}" ;; esac'
        self.ssh.write_text(original.replace("exec sh", corrupt + "\nexec sh"))
        with self.assertRaisesRegex(DevtoolError, r"^remote image verification failed \(1\)$"):
            self.sync()
        self.assertEqual(self.target.read_bytes(), previous)
        self.ssh.write_text(original)
        self.sync()
        self.assertEqual(self.target.read_bytes(), b"new")

    def test_changed_subset(self):
        self.sync()
        other = self.root / "other.tar"
        other.write_bytes(b"new")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            sync_images([str(self.ssh), "--", "user@host.invalid"], str(self.root / "remote"),
                        {"app": self.source, "other": other})
        self.assertIn("1 to sync, 1 unchanged", output.getvalue())
        self.assertEqual((self.target.parent / other.name).read_bytes(), b"new")
