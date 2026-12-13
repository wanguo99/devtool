"""Only locally owned, unreferenced batches can be retired."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.artifacts.release_files import read, write
from devtool_core.artifacts.snapshot import digest, inventory
from devtool_core.execution.releases import clean_local, protect, release_local_reference
from devtool_core.model import DevtoolError
from devtool_core.runtime.output import prepare_output

if __package__:
    from .test_release import package
else:
    from test_release import package


class RetirementTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.output = prepare_output(temp)
        self.state = self.output / "state"
        self.ids = ["build-a", "build-b", "build-c"]
        self.options = ["--build-id", self.ids[0], "--kind", "image", "--local-only"]
        for i, version in enumerate(self.ids):
            package(self.output, version)
            folder = self.output / "target" / version / "app"
            folder.mkdir(parents=True)
            (folder / "file").write_text(version)
            receipt = dict(build_id=version, slot="app", target_sha256=digest(inventory(folder)))
            write(folder / ".devtool-target.json", receipt)
            write(self.state / "targets" / version / "batch.json",
                  dict(release_id=version, profile_sha256="f" * 64, started_at_ns=i,
                       state="COMPLETE", targets={"app": digest(receipt)}))

    def approve(self, argv):
        result = clean_local(self.output, argv)
        self.assertFalse(result["blockers"])
        self.assertFalse(result["applied"])
        return ["--apply", "--plan-sha256", result["plan_sha256"]]

    def test_preview_and_protected_review(self):
        correction = self.approve(self.options)
        self.assertFalse((self.state / "local-retirements").exists())
        ref = protect(self.output, self.ids[0], "delivery-test")
        self.assertEqual(ref, protect(self.output, self.ids[0], "delivery-test"))
        with self.assertRaises(DevtoolError):
            protect(self.output, self.ids[1], "delivery-test")
        with self.assertRaises(DevtoolError):
            release_local_reference(self.output, ["--reference", "delivery-test"])
        self.assertTrue(clean_local(self.output, self.options)["blockers"])
        with self.assertRaises(DevtoolError):
            clean_local(self.output, self.options + correction)
        self.assertTrue((self.output / "image/build-a").exists())

    def test_local_only_reference(self):
        protect(self.output, self.ids[0], "local-test", local_only=True)
        args = ["--reference", "local-test"]
        selected = release_local_reference(self.output, args)
        with self.assertRaises(DevtoolError):
            release_local_reference(self.output, [*args, "--apply", "--plan-sha256", "0" * 64])
        release_local_reference(self.output, [*args, "--apply", "--plan-sha256", selected["plan_sha256"]])
        self.assertFalse(clean_local(self.output, self.options)["blockers"])

    def test_current_previous_and_referenced_are_protected(self):
        for version in self.ids[-2:]:
            args = ["--build-id", version, "--kind", "image", "--local-only"]
            self.assertTrue(clean_local(self.output, args)["blockers"])
        self.assertTrue(clean_local(self.output, self.options[:-1])["blockers"])
        self.assertTrue(clean_local(self.output, ["--build-id", "build-a", "--kind", "target", "--local-only"])["blockers"])
        parent = self.output / "image/build-a"
        root = read(self.state / "firmware/build-a/attempt.json")["manifest_sha256"]
        package(self.output, "reimage", images={}, components={}, reuse={"app": parent, "base": parent},
                reuse_roots={"app": root, "base": root})
        self.assertTrue(clean_local(self.output, self.options)["blockers"])

    def test_immutable_target_scope_and_persistent_build_tree(self):
        mutable = self.output / "build" / "group"
        mutable.mkdir(parents=True)
        (mutable / "keep").write_text("cached")
        args = self.options + ["--kind", "target"]
        confirmation = self.approve(args)
        stale = self.output / "target/build-a/extra"
        stale.write_text("unknown")
        with self.assertRaises(DevtoolError):
            clean_local(self.output, args + confirmation)
        stale.unlink()
        self.assertTrue(clean_local(self.output, args + confirmation)["applied"])
        self.assertFalse((self.output / "target/build-a").exists())
        self.assertFalse((self.output / "image/build-a").exists())
        self.assertEqual((mutable / "keep").read_text(), "cached")

    def test_resume_requires_new_approval_and_rejects_added_files(self):
        args = self.options + ["--kind", "target"]
        confirmation = self.approve(args)
        original = Path.unlink

        def interrupt(path, *args, **kwargs):
            if path.name == "file":
                raise OSError("interrupted retirement")
            return original(path, *args, **kwargs)

        with patch.object(Path, "unlink", interrupt), self.assertRaises(OSError):
            clean_local(self.output, args + confirmation)
        tx = confirmation[-1]
        journal = self.state / "local-retirements" / (tx + ".json")
        self.assertEqual(read(journal)["state"], "FAILED")
        resume = ["--resume", tx]
        unexpected = self.output / "target" / (".retire-" + tx) / "unknown"
        unexpected.write_text("new file")
        with self.assertRaises(DevtoolError):
            clean_local(self.output, resume)
        unexpected.unlink()
        with self.assertRaises(DevtoolError):
            clean_local(self.output, resume + confirmation)
        new = self.approve(resume)
        self.assertNotEqual(new, confirmation)
        self.assertTrue(clean_local(self.output, resume + new)["applied"])
        self.assertEqual(read(journal)["state"], "DONE")
        with self.assertRaises(DevtoolError):
            clean_local(self.output, resume)
