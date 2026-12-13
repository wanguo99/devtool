"""Local, synthetic coverage for release verification and transport I/O."""
import io
import os
from pathlib import Path
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch

from devtool_core.artifacts import firmware, release_files, release_oci
from devtool_core.delivery import managed
from devtool_core.execution.releases import protect
from devtool_core.model import DevtoolError
from devtool_core.runtime.output import prepare_output

if __package__:
    from . import firmware_fixture
    from .test_release import IMAGE, PROFILE, package
else:
    import firmware_fixture
    from test_release import IMAGE, PROFILE, package


class ReleaseVerification(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.output = prepare_output(temp)
        self.sha = package(self.output, "first")["manifest_sha256"]
        self.root = self.output / "image/first"
        self.payload = self.root / "oci/app/payload"
        self.session = firmware.Verification()

    def verify(self):
        return firmware.verify(self.root, expected_root=self.sha, purpose="install", verification=self.session)

    def test_selection_verification_and_protection_share_one_approved_scan(self):
        with patch.object(firmware, "_check", wraps=firmware._check) as check:
            firmware.candidate(self.output, profile_sha256=PROFILE, verification=self.session)
            self.verify()["images"].clear()
            self.assertIn("app", self.verify()["images"])
            protect(self.output, "first", "deploy-one", verification=self.session)
            with self.assertRaises(DevtoolError):
                firmware.verify(self.root, expected_root="0" * 64, verification=self.session)
            self.assertEqual(check.call_count, 1)
            firmware.verify(self.root, expected_root=self.sha)
            self.assertEqual(check.call_count, 2)

    def test_no_protection_after_replacement_with_restored_mtime(self):
        self.verify()
        path = self.payload / "manifest.json"
        before = path.stat()
        other = self.root / "other"
        other.write_bytes(b"x" * before.st_size)
        os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
        other.replace(path)
        with self.assertRaisesRegex(DevtoolError, "changed"):
            protect(self.output, "first", "deploy-one", verification=self.session)
        self.assertFalse((self.output / "state/firmware-references/deploy-one.json").exists())

    def test_verify_each_distinct_file_and_charge_each_layer(self):
        directory = self.output / "shared"
        directory.mkdir()
        first = directory / "a"
        first.write_bytes(b"data")
        (directory / "b").hardlink_to(first)
        (directory / "c").write_bytes(b"data")
        with patch.object(release_files, "digest_file", wraps=release_files.digest_file) as digest:
            self.assertEqual(len(release_files.inventory(directory)), 3)
            self.assertEqual(digest.call_count, 2)
        self.verify()
        other = "sha256:" + "9" * 64
        images = {IMAGE: self.payload, other: self.root / "oci/base/payload"}
        with self.assertRaisesRegex(DevtoolError, "unverified"):
            self.session.payload(self.payload, other)
        with patch.object(managed, "_unpacked", return_value=123):
            desired = managed._describe(IMAGE, self.payload)
        # The fixture emits the same config twice. Use a second key here
        # to exercise the allocation of identical layers across images.
        with (patch.object(self.session, "payload", wraps=lambda path, _: firmware.Verification.payload(
                self.session, path, IMAGE)), patch.object(managed, "_unpacked", return_value=123) as unpack):
            records = managed._verified_images(self.session, images)
            self.assertEqual(records[IMAGE], desired)
            self.assertEqual(records[other]["allocation"], 123)
            unpack.assert_called_once()

    def test_measure_unique_layers_concurrently_and_charge_repeats(self):
        self.verify()
        row = self.session.payload(self.payload, IMAGE)
        row.update(layers=["a", "b", "a"], entries={"a": ["1", 12], "b": ["2", 7]})
        barrier = threading.Barrier(2, timeout=5)

        def measure(path):
            barrier.wait()
            return {"a": 9, "b": 2}[path.name]

        with patch.object(self.session, "payload", return_value=row), patch.object(managed, "_unpacked", measure):
            self.assertEqual(managed._verified_images(self.session, {IMAGE: self.payload})[IMAGE]["allocation"], 20)

    def test_revision_is_bound_before_reservation_and_probe_is_read_only(self):
        self.verify()
        phases = []

        def call(_, request):
            phases.append(request["phase"])
            if request["phase"] != "check":
                self.assertEqual(request["expected_revision"], "before")
            return {"request_id": request["request_id"], "revision": "before" if request["phase"] == "check" else "after"}

        with (patch.object(managed, "_call", call), patch.object(managed, "_send") as send,
              patch.object(managed, "_unpacked", return_value=123)):
            args = dict(host="dev@example.invalid", root="/srv/example", project="example",
                        spec={"compose": {}}, images={IMAGE: self.payload}, verification=self.session)
            managed.run("deploy", dry_run=True, **args)
            with self.assertRaisesRegex(DevtoolError, "reservation changed"):
                managed.run("deploy", **args)
            self.assertEqual(phases, ["check", "probe", "check", "prepare"])
            send.assert_not_called()

    def test_change_during_send_prevents_activation(self):
        self.verify()
        phases = []

        def call(_, request):
            phases.append(request["phase"])
            return {"request_id": request["request_id"], "revision": "a", "missing": {}}

        def send(*_):
            (self.payload / "new").write_bytes(b"new")

        with (patch.object(managed, "_call", call), patch.object(managed, "_send", send),
              patch.object(managed, "_unpacked", return_value=123),
              patch.object(managed, "_describe", side_effect=AssertionError("unneeded scan")),
              self.assertRaisesRegex(DevtoolError, "changed")):
            managed.run("deploy", host="dev@example.invalid", root="/srv/example", project="example",
                        spec={"compose": {}}, images={IMAGE: self.payload}, verification=self.session)
        self.assertEqual(phases, ["check", "prepare"])


class StreamExport(unittest.TestCase):
    def setUp(self):
        self.output = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_failed_stream_reaps_writer_and_releases_temporary_tag(self):
        for exit_status in (None, 1):
            with (self.subTest(exit_status=exit_status),
                  patch.object(release_oci, "docker_identity", return_value=IMAGE + " linux/arm64"),
                  patch.object(release_oci, "run_checked") as docker,
                  patch.object(release_oci.subprocess, "Popen") as popen):
                proc = popen.return_value.__enter__.return_value
                proc.stdout = io.BytesIO()
                if exit_status:
                    firmware_fixture.save(proc.stdout, "demo")
                    proc.stdout.seek(0)
                proc.poll.return_value = proc.wait.return_value = exit_status
                with self.assertRaises(DevtoolError):
                    release_oci.export_image(self.output, "app" + str(exit_status), IMAGE, "arm64", "batch", None)
                self.assertEqual(proc.kill.call_count, int(exit_status is None))
                popen.return_value.__exit__.assert_called_once()
                tag = docker.call_args_list[0].args[0][-1]
                self.assertEqual(docker.call_args.args[0], ["docker", "image", "rm", tag])
                self.assertFalse(list(self.output.rglob("*.tar")))

    def test_malformed_stream_cannot_publish_batch(self):
        with (patch.object(firmware_fixture, "save", side_effect=lambda output, _: output.write(b"invalid")),
              self.assertRaises(DevtoolError)):
            package(self.output, "broken")
        receipt = release_files.read(self.output / "state/firmware/broken/attempt.json")
        self.assertEqual(receipt["state"], "FAILED")
        self.assertFalse(list((self.output / "image").iterdir()))

    def test_stream_rejects_links_duplicates_and_escape(self):
        for i, path in enumerate(("manifest.json", "link", "../escape")):
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode="w") as tar:
                tar.addfile(tarfile.TarInfo("manifest.json"))
                item = tarfile.TarInfo(path)
                if path == "link":
                    item.type = tarfile.SYMTYPE
                    item.linkname = "manifest.json"
                tar.addfile(item)
            stream.seek(0)
            with self.subTest(path=path), self.assertRaises(DevtoolError):
                release_oci._extract(stream, self.output / str(i))
        self.assertFalse((self.output / "escape").exists())
