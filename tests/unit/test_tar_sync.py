"""Exercise actual rsync against its own receiver over a local stand-in for SSH."""
import contextlib
import io
import json
import tarfile
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from devtool_core.delivery.tar_sync import _transfer, sync_images
from devtool_core.delivery.managed_target import image_tag
from devtool_core.model import DevtoolError


class DockerSaveTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "example.tar"

    def archive(self, manifest):
        with tarfile.open(self.path, "w") as tar:
            data = json.dumps(manifest).encode()
            item = tarfile.TarInfo("manifest.json")
            item.size = len(data)
            tar.addfile(item, io.BytesIO(data))

    def test_tag_from_single_manifest(self):
        self.archive([{"RepoTags": ["example.invalid/sample:1"]}])
        self.assertEqual(image_tag(self.path), "example.invalid/sample:1")

    def test_missing_or_ambiguous_tag(self):
        for manifest in ([], [{}], [{"RepoTags": []}], [{"RepoTags": ["image:1", "image:2"]}],
                         [{"RepoTags": ["a"]}, {"RepoTags": ["b"]}], [{"RepoTags": ["$name"]}]):
            self.archive(manifest)
            with self.subTest(manifest=manifest), self.assertRaises(DevtoolError):
                image_tag(self.path)

    def test_invalid_image_file(self):
        for value in (None, b"invalid"):
            if value:
                self.path.write_bytes(value)
            with self.assertRaises(DevtoolError):
                image_tag(self.path)
        self.path.unlink()
        self.path.symlink_to("other.tar")
        with self.assertRaises(DevtoolError):
            image_tag(self.path)


class ProgressTests(unittest.TestCase):
    def test_byte_count_with_and_without_suffix(self):
        for unit in ("", "B"):
            with self.subTest(unit=unit), contextlib.redirect_stdout(io.StringIO()) as output:
                row = f"        1048576{unit} 100%    1MB/s    0:00:01"
                _transfer(["printf", "%s", f"\r1KiB  50% ignored\r{row}\r{row}\n"], {})
                self.assertEqual(output.getvalue().splitlines(), ["归档处理    100%  1.00 MiB"])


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
        self.assertRegex(self.sync(), r"复用数据 +1023\.00 KiB")
        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())
        unchanged = self.sync()
        self.assertIn("待同步 0 个，未变化 1 个", unchanged)
        self.assertIn("[复用归档] app.tar", unchanged)
        self.assertNotIn("增量传输", unchanged)

    def test_first_transfer_progress_and_stats(self):
        output = self.sync()
        self.assertIn("[本地校验] app.tar  1.00 MiB", output)
        self.assertIn("[待传输] app.tar", output)
        self.assertEqual(output.count("100%  1.00 MiB"), 1)
        self.assertIn("实际发送", output)
        self.assertIn("归档传输及校验完成", output)
        self.assertNotIn(str(self.root), output)
        self.assertNotIn("host.invalid", output)

    def test_failed_transfer_hides_diagnostics(self):
        script = self.ssh.read_text().replace("shift 3", "echo secret; echo secret >&2; exit 23")
        self.ssh.write_text(script)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaisesRegex(DevtoolError, "image rsync failed"):
            sync_images([str(self.ssh), "--", "user@host.invalid"],
                        str(self.root / "remote"), {"app": self.source})
        self.assertNotIn("secret", output.getvalue())
        self.assertNotIn("归档传输及校验完成", output.getvalue())
        self.assertFalse(self.target.exists())

    def test_reordered_blobs_reuse_original_basis(self):
        self.sync()
        old = self.source.read_bytes()
        self.source.write_bytes(old[524288:] + old[:524288])
        self.assertIn("增量数据    0 B", self.sync())
        self.assertEqual(self.target.read_bytes(), self.source.read_bytes())

    def test_interrupted_update_reuses_prefix_and_previous_suffix(self):
        self.sync()
        data = os.urandom(262144) + self.source.read_bytes()[262144:]
        self.source.write_bytes(data)
        partial = self.target.parent / ".partial" / self.target.name
        partial.write_bytes(data[:131072])
        self.assertIn("增量数据    128.00 KiB", self.sync())
        self.assertEqual(self.target.read_bytes(), data)

    def test_resume(self):
        partial = self.target.parent / ".partial" / self.target.name
        partial.parent.mkdir(parents=True)
        partial.write_bytes(self.source.read_bytes()[:512 * 1024])
        self.assertRegex(self.sync(), r"复用数据 +51[12]\.\d{2} KiB")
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
        self.assertIn("待同步 1 个，未变化 1 个", output.getvalue())
        self.assertIn("[复用归档] app.tar", output.getvalue())
        self.assertIn("[待传输] other.tar", output.getvalue())
        self.assertEqual((self.target.parent / other.name).read_bytes(), b"new")
