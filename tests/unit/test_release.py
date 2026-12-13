"""Native seal, independent verification, explicit reuse and retention boundaries."""
from pathlib import Path
import tempfile
import unittest

from devtool_core.artifacts.firmware import candidate, seal, verify
from devtool_core.artifacts.release_files import digest_file, finish, read, write
from devtool_core.model import DevtoolError

if __package__:
    from .firmware_fixture import IMAGE, local_docker
else:
    from firmware_fixture import IMAGE, local_docker


PROFILE = "f" * 64
BASE = "example.invalid/base@" + IMAGE
LAYERS = {"app": "b" * 64}


def package(root, build_id, **options):
    worker = {"commands": [["worker"]], "container": {"network_mode": "none"}, "dependencies": ["prepare"]}
    init = {"commands": [["prepare"]], "container": {}, "oneshot": True, "image_key": "app"}
    other = {"commands": [["store"]], "container": {"network_mode": "none"}}
    deployment = {"schema": 1, "profile": "demo", "project": "demo", "root": "/srv/demo",
                  "tasks": {"worker": worker, "prepare": init, "store": other}}
    firmware = {"topology": "demo", "services": {"worker": "app", "store": "base"},
                "runtime_contract": "demo-v1", "members": {"app": {"task": "tool.worker"}, "base": {"source": "fixed"}}}
    component = {"component": "tool.worker", "base_image": BASE, "build_id": build_id, "target_sha256": "c" * 64,
                 "test_only": False, "sources": {"code": {"sha256": "d"*64}}, "runtime_layer_sha256": LAYERS["app"]}
    params = dict(deployment=deployment, firmware=firmware, architecture="arm64", platform="board",
                  profile_sha256=PROFILE, images={"app": IMAGE, "base": BASE}, components={"app": component},
                  expected_layers=LAYERS, expected_auxiliary={"base": BASE}, expected_bases={"app": BASE})
    with local_docker():
        return seal(root, build_id, **{**params, **options})


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.release = package(self.root, "first")
        self.first = self.root / "image" / "first"
        self.sha = self.release["manifest_sha256"]

    def test_explicit_reimage_and_immutable_targets(self):
        row = package(self.root, "other", images={}, components={}, reuse={"app": self.first, "base": self.first},
                      reuse_roots={"base": self.sha, "app": self.sha})
        other = self.root / "image/other"
        orig = verify(self.first, expected_root=self.sha)
        new = verify(other, expected_root=row["manifest_sha256"], purpose="install")
        self.assertEqual(new["images"], orig["images"])
        self.assertEqual(new["services"]["prepare"], new["services"]["worker"])
        self.assertFalse((other / "oci/app/archive.json").samefile(self.first / "oci/app/archive.json"))
        self.assertEqual(candidate(self.root, profile_sha256=PROFILE), row)
        with self.assertRaises(DevtoolError):
            package(self.root, "other")
        with self.assertRaises(DevtoolError):
            candidate(self.root, profile_sha256="b"*64)

    def test_reuse_requires_one_approval_per_slot_and_matching_base(self):
        reused = dict(images={}, components={}, reuse={"app": self.first, "base": self.first})
        approved = {"app": self.sha, "base": self.sha}
        for i, roots in enumerate(({}, {"app": self.sha}, dict(approved, app="0" * 64),
                                   dict(approved, extra=self.sha))):
            with self.subTest(i=i), self.assertRaises(DevtoolError):
                package(self.root, f"bad-{i}", **reused, reuse_roots=roots)
        bad = {"app": "example.invalid/another@" + IMAGE}
        with self.assertRaisesRegex(DevtoolError, "base image"):
            package(self.root, "wrong-base", **reused, reuse_roots=approved, expected_bases=bad)
        with self.assertRaisesRegex(DevtoolError, "base image"):
            package(self.root, "retained-base", images={"base": BASE}, components={},
                    retain_from=self.first, retain_root=self.sha, expected_bases=bad)

    def test_failed_attempt_blocks_implicit_selection(self):
        with self.assertRaises(DevtoolError):
            package(self.root, "bad", images={"base": BASE}, components={}, reuse={"app": self.first},
                    reuse_roots={"app": self.sha}, expected_layers={"app": "a" * 64})
        self.assertFalse((self.root / "image/bad").exists())
        with self.assertRaises(DevtoolError):
            candidate(self.root, profile_sha256=PROFILE)
        self.assertEqual(candidate(self.root, profile_sha256=PROFILE, build_id="first"), self.release)

    def test_newer_component_batch_does_not_select_stale_candidate(self):
        write(self.root / "state/targets/new/batch.json",
              dict(release_id="new", profile_sha256=PROFILE, state="FAILED",
                   started_at_ns=self.release["started_at_ns"] + 1))
        with self.assertRaisesRegex(DevtoolError, "newer component"):
            candidate(self.root, profile_sha256=PROFILE)
        self.assertEqual(candidate(self.root, profile_sha256=PROFILE, build_id="first"), self.release)

    def test_retained_image_and_layer_require_independent_parent(self):
        row = package(self.root, "partial", images={"base": BASE}, components={}, retain_from=self.first,
                      retain_root=self.sha)
        partial = self.root / "image/partial"
        approved = row["manifest_sha256"]
        parent = dict(existing=self.first, existing_root=self.sha)
        doc = verify(partial, expected_root=approved, purpose="update", **parent)
        self.assertEqual(doc["build"]["retained_runtime_layers"], LAYERS)
        self.assertEqual(candidate(self.root, build_id="partial", profile_sha256=PROFILE), row)
        for kwargs in (dict(purpose="install"), dict(purpose="update"),
                       dict(purpose="update", existing=self.first, existing_root="a"*64)):
            with self.assertRaises(DevtoolError):
                verify(partial, expected_root=approved, **kwargs)
        doc["build"]["retained_runtime_layers"] = {}
        (partial / "manifest.json").unlink()
        approved = finish(partial, doc)
        with self.assertRaisesRegex(DevtoolError, "retained"):
            verify(partial, expected_root=approved, purpose="update", **parent)
        with self.assertRaisesRegex(DevtoolError, "auxiliary"):
            package(self.root, "bad-aux", images={"app": IMAGE}, retain_from=self.first, retain_root=self.sha,
                    expected_auxiliary={})

    def test_rejected_release_members(self):
        path = self.first / "manifest.json"
        raw = path.read_bytes()
        path.write_bytes(b'{"schema":2,' + raw[1:])
        with self.assertRaisesRegex(DevtoolError, "duplicate"):
            verify(self.first, expected_root=digest_file(path))
        path.write_bytes(raw)
        separate = self.root / "outside"
        separate.write_text("ignored")
        (self.first / "evil").symlink_to(separate)
        with self.assertRaisesRegex(DevtoolError, "unsafe"):
            verify(self.first, expected_root=self.sha)
        (self.first / "evil").unlink()
        (self.first / "oci/app/payload/manifest.json").write_text("{}")
        with self.assertRaisesRegex(DevtoolError, "checksum"):
            verify(self.first, expected_root=self.sha)

    def test_even_reapproved_root_must_match_images_and_metadata(self):
        path = self.first / "manifest.json"
        doc = read(path)
        for slot, field, value in (("app", "config_digest", "sha256:" + "9"*64),
                                   ("base", "manifest_digest", "sha256:" + "a"*64)):
            previous = doc["images"][slot][field]
            doc["images"][slot][field] = value
            path.unlink()
            with self.assertRaises(DevtoolError):
                verify(self.first, expected_root=finish(self.first, doc))
            doc["images"][slot][field] = previous
        write(self.first / "extra.json", {})
        path.unlink()
        with self.assertRaisesRegex(DevtoolError, "unexpected"):
            verify(self.first, expected_root=finish(self.first, doc))
