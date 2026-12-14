"""Exercise the OCI primitives independently of the removed batch writer."""
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.artifacts import release_oci
from devtool_core.model import DevtoolError
from . import firmware_fixture
from .firmware_fixture import IMAGE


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
