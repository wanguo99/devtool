"""Synthetic Compose daemon and transport. No system SSH or Docker required."""
import copy
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.delivery import managed
from devtool_core.delivery import managed_target as target
from devtool_core.model import DevtoolError


APP = "stack"
RELEASE = "0" * 64
IMAGE = "sha256:" + "1" * 64
NEXT = "sha256:" + "2" * 64
BINDING = b'{"key":"redact-me"}'


def spec(image=IMAGE):
    return {"manifest_sha256": RELEASE if image == IMAGE else "3" * 64,
            "checks": {"api": ["check"]}, "required": {"start": ["permit"], "deploy": ["permit"]},
            "oneshot": ["init"], "compose": {
                "services": {
                    "init": {"image": IMAGE, "container_name": "init", "network_mode": "none",
                             "volumes": ["./data/db:/db:rw"]},
                    "api": {"image": image, "container_name": "worker", "networks": ["private"],
                            "depends_on": {"init": {"condition": "service_completed_successfully"}},
                            "volumes": ["./secrets/entry:/entry:ro", "store:/var/data:rw"]}},
                "networks": {"private": {"ipam": {"config": [{"subnet": "10.10.0.0/24"}]}}},
                "volumes": {"store": {}}}}


def payload(root):
    """One tiny Docker OCI image with real content digests."""
    root.mkdir()
    blobs = root / "blobs/sha256"
    blobs.mkdir(parents=True)

    def write(data):
        b = json.dumps(data).encode()
        sha = hashlib.sha256(b).hexdigest()
        (blobs / sha).write_bytes(b)
        return {"digest": "sha256:" + sha, "size": len(b)}
    config = write({"os": "linux"})
    index = write({"config": config, "layers": []})
    index["annotations"] = {"io.containerd.image.name": "library/api:v1"}
    raw = {"Config": "blobs/sha256/" + config["digest"][7:], "RepoTags": ["library/api:v1"], "Layers": []}
    (root / "index.json").write_text(json.dumps({"manifests": [index]}))
    (root / "manifest.json").write_text(json.dumps([raw]))
    (root / "oci-layout").write_text(json.dumps({"imageLayoutVersion": "1.0.0"}))
    return config["digest"]


class Daemon:
    def __init__(self):
        self.objects = {kind: {} for kind in ("image", "container", "network", "volume")}
        self.objects["image"] = {"v1": {"Id": IMAGE, "Config": {}}, "v2": {"Id": NEXT, "Config": {}}}
        self.generation = 0
        self.fail = False

    def inspect(self, kind, name):
        for key, obj in self.objects[kind].items():
            if key == name or obj.get("Id") == name:
                return obj

    def command(self, args, **options):
        if args[0] == "ip":
            return "[]"
        if args[1] == "info":
            return '{"DockerRootDir":"/"}'
        if args[1] == "compose":
            if "up" in args:
                doc = json.loads(Path(args[args.index("--file") + 1]).read_text())
                self.generation += 1
                for kind, key, name in target.planned(doc, APP):
                    section = "services" if kind == "container" else kind + "s"
                    row = doc[section][key]
                    role = "service" if kind == "container" else kind
                    labels = {**row["labels"], target.COMPOSE + role: key, target.COMPOSE + "project": APP}
                    item = {"Name": name, "Id": key + str(self.generation), "Labels": labels}
                    if kind == "container":
                        item.update(Config={"Labels": labels}, Image=row["image"],
                                    State={"Running": key != "init", "Status": "exited", "ExitCode": 0})
                        self.objects[kind][name] = item
                    else:
                        item.update(CreatedAt="time", Mountpoint="/var/data", IPAM={}, Options={})
                        self.objects[kind].setdefault(name, item)
            if "logs" in args:
                return "redact-me"
        elif args[1] == "exec":
            if self.fail:
                raise target.Rejected("check failed")
        elif args[1] == "stop":
            self.inspect("container", args[2])["State"]["Running"] = False
        elif args[2] == "rm":
            obj = self.inspect(args[1], args[-1])
            del self.objects[args[1]][obj["Name"]]
        else:
            raise AssertionError(args)
        return ""


class ManagedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = patch.dict(os.environ, {"HOME": tmp.name})
        home.start()
        self.addCleanup(home.stop)
        self.root = Path(tmp.name) / "managed"
        self.daemon = Daemon()
        self.client = dict(root=self.root, project=APP, host="dev@example.invalid")
        self.archives = {IMAGE: {"index": IMAGE, "tag": "v1", "entries": {}}, NEXT: {"index": NEXT, "tag": "v2", "entries": {}}}
        for module, name, replacement in (
            (target, "inspect", self.daemon.inspect),
            (target, "inventory", lambda kind: list(self.daemon.objects[kind].values())),
            (target, "command", self.daemon.command),
            (managed, "_describe", lambda k, p: self.archives[k]),
            (managed, "_call", lambda _, req: target.execute(copy.deepcopy(req))),
        ):
            mock = patch.object(module, name, replacement)
            mock.start()
            self.addCleanup(mock.stop)

    def call(self, op, **kwargs):
        return managed.run(op, **self.client, **kwargs)

    def update(self, **kwargs):
        kwargs.setdefault("files", {"secrets/entry": BINDING})
        kwargs.setdefault("partial", True)
        return self.call("update", **kwargs)

    def deploy(self, **kwargs):
        kwargs.setdefault("files", {"secrets/entry": BINDING})
        return self.call("deploy", spec=spec(), grants=["permit"], images={IMAGE: "archive"}, **kwargs)

    def apply(self, op, **kwargs):
        plan = self.call(op)
        return self.call(op, expected_revision=plan["revision"], plan_sha256=plan["plan_sha256"],
                         apply=True, **kwargs)

    def test_lifecycle_and_ownership(self):
        self.assertEqual(self.call("status")["state"], "EMPTY")
        self.deploy(dry_run=True)
        self.assertFalse(self.root.exists())
        initial = self.deploy(request_id="alpha")
        self.assertEqual(initial["observed_state"], "READY")
        self.assertTrue(self.deploy(request_id="alpha")["replayed"])
        self.assertNotIn("redact-me", (self.root / "ledger.json").read_text())
        self.assertNotIn("redact-me", self.call("logs")["logs"])
        self.assertEqual((self.root / "generations/alpha/secrets/entry").stat().st_mode & 0o777, 0o600)
        with self.assertRaises(target.Rejected):
            self.deploy()
        with self.assertRaises(target.Rejected):
            self.update(spec=spec(NEXT), images={NEXT: "archive"})
        self.call("stop")
        with self.assertRaises(target.Rejected):
            self.update(spec=spec(NEXT))
        self.assertTrue(self.update(spec=spec())["unchanged"])
        queued = self.update(spec=spec(NEXT), images={NEXT: "archive"}, request_id="beta")
        self.assertEqual(queued["state"], "STAGED")
        self.assertEqual((self.root / "generations/beta/secrets/entry").read_bytes(), BINDING)
        with self.assertRaises(target.Rejected):
            self.call("start")
        with self.assertRaises(target.Rejected):
            self.call("start", expected_revision=initial["revision"], grants=["permit"])
        self.assertEqual(self.call("start", grants=["permit"])["previous"], RELEASE)
        self.assertEqual(self.call("rollback")["current"], RELEASE)
        self.call("stop")
        with self.assertRaises(target.Rejected):
            self.call("clean", apply=True)
        self.assertEqual(self.apply("clean")["state"], "RETIRED")
        self.assertIn("stack_store", self.daemon.objects["volume"])
        self.assertEqual(self.apply("restore-retired")["observed_state"], "READY")
        self.daemon.objects["container"]["worker"]["Id"] = "other"
        self.assertEqual(self.call("status")["observed_state"], "UNKNOWN")
        with self.assertRaises(target.Rejected):
            self.call("stop")

    def online(self, **kwargs):
        params = dict(spec=spec(NEXT), grants=["permit"], images={NEXT: "archive"}, request_id="next")
        return self.update(**{**params, **kwargs})

    def test_online_update_replay_and_noop_new_batch(self):
        initial = self.deploy(request_id="first")
        updated = self.online()
        self.assertEqual(updated["previous"], initial["current"])
        self.assertEqual(updated["current"], spec(NEXT)["manifest_sha256"])
        self.assertEqual(updated["state"], "READY")
        self.assertEqual(updated["observed_state"], "READY")
        self.assertNotEqual(updated["revision"], initial["revision"])
        self.assertTrue(self.online()["replayed"])
        ids = copy.deepcopy(self.daemon.objects)
        changed_batch = dict(spec(NEXT), manifest_sha256="4" * 64)
        with patch.object(target, "stop", side_effect=AssertionError("stop")), \
                patch.object(managed, "_send", side_effect=AssertionError("transfer")):
            result = self.online(spec=changed_batch, request_id="same")
            self.assertTrue(result["unchanged"])
            self.assertEqual(result["requested"], "4" * 64)
            self.assertEqual(result["current"], updated["current"])
            self.assertEqual(result["revision"], updated["revision"])
            self.assertTrue(self.online(spec=changed_batch, request_id="same")["replayed"])
            with self.assertRaisesRegex(target.Rejected, "previously used"):
                self.online(request_id="same")
        self.assertEqual(self.daemon.objects, ids)
        self.assertEqual(self.daemon.generation, 2)
        self.assertFalse((self.root / "generations/same").exists())
        self.assertEqual(self.call("rollback")["current"], RELEASE)

    def test_effective_changes_and_stopped_update(self):
        self.deploy()
        env = spec()
        env["compose"]["services"]["api"]["environment"] = {"TEST": "changed"}
        self.assertEqual(self.online(spec=env, images={})["state"], "READY")
        self.assertEqual(self.daemon.generation, 2)
        args = dict(spec=env, images={IMAGE: "archive"}, partial=False, files={"secrets/entry": b"new"})
        self.assertEqual(self.online(**args, request_id="rotate")["state"], "READY")
        self.assertEqual(self.daemon.generation, 3)
        self.call("stop")
        self.assertTrue(self.online(**args, request_id="same")["unchanged"])
        self.assertEqual(self.call("status")["state"], "STOPPED")
        self.assertEqual(self.online(**dict(args, spec=spec()), request_id="other")["state"], "STAGED")
        with self.assertRaises(target.Rejected):
            self.online(**args, request_id="conflict")
        self.assertEqual(self.daemon.generation, 3)
        self.assertEqual(self.call("status")["observed_state"], "STOPPED")

    def test_online_requires_authorization_and_retained_service_identity(self):
        self.deploy()
        for operation in ("update", "stop", "start", "recover", "rollback"):
            candidate = spec(NEXT)
            candidate["required"][operation] = ["additional"]
            with self.subTest(operation=operation), self.assertRaisesRegex(target.Rejected, "authorization"):
                self.online(spec=candidate)
            self.assertIsNone(self.call("status")["transfer"])
        self.online()
        with self.assertRaisesRegex(target.Rejected, "omitted service"):
            self.online(spec=spec(), images={}, request_id="changed")
        self.assertEqual(self.daemon.generation, 2)

    def test_online_resume_checks_revision_and_ownership(self):
        initial = self.deploy()
        with patch.object(managed, "_send", side_effect=DevtoolError("interrupted")), self.assertRaises(DevtoolError):
            self.online()
        self.assertEqual(self.call("status")["transfer"], "next")
        self.assertEqual(self.call("status")["observed_state"], "READY")
        with self.assertRaisesRegex(target.Rejected, "reserved"):
            self.online(request_id="other")
        with self.assertRaisesRegex(target.Rejected, "revision"):
            self.online(expected_revision="stale")
        obj = self.daemon.objects["container"]["worker"]
        obj["Id"] = "replaced"
        with self.assertRaisesRegex(target.Rejected, "identity changed"):
            self.online()
        obj["Id"] = "api1"
        self.assertEqual(self.online(expected_revision=initial["revision"])["state"], "READY")
        self.assertEqual(self.daemon.generation, 2)

    def test_online_preparation_resumes_using_promoted_cache_without_downtime(self):
        self.deploy()
        del self.daemon.objects["image"]["v2"]
        blob = b"new-layer"
        sha = hashlib.sha256(blob).hexdigest()
        member = "blobs/sha256/" + sha
        self.archives[NEXT]["entries"] = {member: [sha, len(blob)]}

        def send(client, images, missing, key):
            self.assertTrue(self.daemon.objects["container"]["worker"]["State"]["Running"])
            self.assertEqual(missing, {NEXT: [member]})
            dest = self.root / "incoming" / key / NEXT[7:] / member
            dest.parent.mkdir(parents=True)
            dest.write_bytes(blob)

        with patch.object(managed, "_send", send), patch.object(target, "import_image", side_effect=InterruptedError), \
                self.assertRaises(InterruptedError):
            self.online()
        self.assertEqual(self.call("status")["observed_state"], "READY")
        self.assertEqual(self.call("status")["transfer"], "next")

        def load(*args):
            self.assertTrue(self.daemon.objects["container"]["worker"]["State"]["Running"])
            self.daemon.objects["image"]["v2"] = {"Id": NEXT, "Config": {}}

        with patch.object(managed, "_send", return_value=None) as sender, patch.object(target, "import_image", load):
            self.assertEqual(self.online()["observed_state"], "READY")
            self.assertEqual(sender.call_args.args[2], {})
        self.assertEqual(self.daemon.generation, 2)

    def test_activation_rechecks_reservation_before_stop(self):
        self.deploy()
        render = target.compose_file

        def tamper(*args):
            render(*args)
            path = self.root / "ledger.json"
            state = json.loads(path.read_bytes())
            state["revision"] = "new-revision"
            path.write_text(json.dumps(state))

        with patch.object(target, "compose_file", tamper), self.assertRaisesRegex(target.Rejected, "reservation"):
            self.online()
        self.assertEqual(self.call("status")["observed_state"], "READY")
        self.assertEqual(self.daemon.generation, 1)

    def test_online_unknown_outcome_blocks_duplicate_switch(self):
        initial = self.deploy()
        with patch.object(target, "start", side_effect=subprocess.TimeoutExpired("compose", 1)), \
                self.assertRaises(subprocess.TimeoutExpired):
            self.online()
        result = self.call("status")
        self.assertEqual(result["pending_request"], "next")
        self.assertEqual(result["pending_phase"], "starting")
        self.assertNotEqual(result["revision"], initial["revision"])
        with self.assertRaisesRegex(target.Rejected, "recover"):
            self.online()
        self.assertEqual(self.daemon.generation, 1)
        self.assertEqual(self.apply("recover", grants=["permit"])["observed_state"], "READY")

    def test_online_stateful_failure_requires_review(self):
        self.deploy()
        self.daemon.fail = True
        with self.assertRaisesRegex(target.Rejected, "persistent"):
            self.online()
        self.assertEqual(self.call("status")["pending"], "update")
        self.daemon.fail = False
        with self.assertRaisesRegex(target.Rejected, "authorization"):
            self.apply("recover")
        result = self.apply("recover", grants=["permit"])
        self.assertEqual(result["current"], RELEASE)
        self.assertEqual(result["observed_state"], "READY")
        with self.assertRaisesRegex(target.Rejected, "Previously reserved"):
            self.online()

    def test_online_failure_before_activation_restores_running_release(self):
        self.deploy()
        stop = target.stop

        def fail(resources):
            stop(resources)
            raise target.Rejected("stop failed")

        with patch.object(target, "stop", fail), self.assertRaisesRegex(target.Rejected, "Restored READY"):
            self.online()
        self.assertEqual(self.call("status")["observed_state"], "READY")
        self.assertIsNone(self.call("status")["pending"])

    def test_stateless_failure_restores_once_and_rejects_retry(self):
        old, new = spec(), spec(NEXT)
        for declaration in (old, new):
            doc = declaration["compose"]
            del doc["volumes"]
            del doc["services"]["init"]["volumes"]
            doc["services"]["api"]["volumes"].pop()
        self.call("deploy", spec=old, images={IMAGE: "archive"}, files={"secrets/entry": BINDING}, grants=["permit"])

        def fail_new(args, **kwargs):
            if args[1] == "exec" and self.daemon.generation == 2:
                raise target.Rejected("not healthy")
            return self.daemon.command(args, **kwargs)

        with patch.object(target, "command", fail_new), self.assertRaisesRegex(target.Rejected, "Restored READY"):
            self.online(spec=new)
        self.assertEqual(self.call("status")["current"], RELEASE)
        self.assertEqual(self.call("status")["observed_state"], "READY")
        with self.assertRaisesRegex(target.Rejected, "Previously reserved"):
            self.online(spec=new)
        self.assertEqual(self.daemon.generation, 3)

    def test_private_files_bind_reservations_and_replays(self):
        files = {"secrets/entry": BINDING, "secrets/other": b"second"}
        with patch.object(managed, "_send", side_effect=DevtoolError("interrupted")):
            with self.assertRaises(DevtoolError):
                self.deploy(request_id="alpha", files=files)
        for completed in (False, True):
            before = (self.root / "ledger.json").read_bytes()
            for changed in ({**files, "secrets/entry": b"changed"},
                            {"secrets/entry": BINDING, "secrets/renamed": b"second"}, {}):
                with self.subTest(completed=completed, files=list(changed)), self.assertRaises(target.Rejected):
                    self.deploy(request_id="alpha", files=changed)
            self.assertEqual((self.root / "ledger.json").read_bytes(), before)
            result = self.deploy(request_id="alpha", files=dict(reversed(files.items())))
            self.assertEqual(result.get("replayed", False), completed)
        self.assertEqual(self.daemon.generation, 1)

    def test_activation_verifies_private_files_before_writes(self):
        call = managed._call
        def substitute(client, request):
            if request["phase"] == "activate":
                request["files"]["secrets/entry"] = "e30="
            else:
                self.assertNotIn("files", request)
            return call(client, request)
        with patch.object(managed, "_call", substitute), self.assertRaisesRegex(target.Rejected, "Private inputs"):
            self.deploy(request_id="alpha")
        self.assertFalse((self.root / "generations").exists())
        self.assertEqual(self.call("status")["transfer"], "alpha")
        self.assertEqual(self.deploy(request_id="alpha")["state"], "READY")

    def test_empty_private_binding_is_signed(self):
        declaration = spec()
        declaration["compose"]["services"]["api"]["volumes"].pop(0)
        args = dict(spec=declaration, images={IMAGE: "archive"}, grants=["permit"], request_id="alpha")
        self.call("deploy", **args)
        saved = json.loads((self.root / "ledger.json").read_bytes())
        self.assertEqual(saved["completed"]["alpha"], target.digest(
            ["deploy", declaration, {IMAGE: self.archives[IMAGE]}, False, {}]))
        self.assertTrue(self.call("deploy", files={}, **args)["replayed"])
        with self.assertRaises(target.Rejected):
            self.call("deploy", files={"secrets/entry": BINDING}, **args)

    def test_authorization_replay_and_mutated_plan(self):
        self.deploy(request_id="first")
        with self.assertRaises(target.Rejected):
            self.call("deploy", spec=spec(NEXT), images={IMAGE: "a", NEXT: "b"},
                      grants=["permit"], request_id="first")
        self.call("stop")
        initial = self.call("clean")
        self.call("start", grants=["permit"])
        self.call("stop")
        with self.assertRaises(target.Rejected):
            self.call("clean", expected_revision=initial["revision"],
                      apply=True, plan_sha256=initial["plan_sha256"])
        with self.assertRaises(target.Rejected):
            self.call("clean", expected_revision=self.call("status")["revision"],
                      apply=True, plan_sha256="bad")
        with self.assertRaisesRegex(target.Rejected, "Partial update"):
            self.update(spec=spec(), files={"secrets/entry": b"new"})
        self.assertEqual(self.call("status")["state"], "STOPPED")

    def test_update_private_only_rotation_and_rollback(self):
        self.deploy(request_id="alpha", files={"secrets/entry": BINDING, "secrets/old": b"obsolete"})
        self.call("stop")
        new_files = {"secrets/entry": b"new"}
        args = dict(spec=spec(), images={IMAGE: "archive"}, files=new_files, request_id="beta")
        result = self.call("update", **args)
        self.assertEqual(result["state"], "STAGED")
        old = self.root / "generations/alpha/secrets/entry"
        new = self.root / "generations/beta/secrets/entry"
        self.assertEqual(new.read_bytes(), b"new")
        self.assertEqual(old.read_bytes(), BINDING)
        self.assertFalse((new.parent / "old").exists())
        self.assertEqual(new.stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.call("update", **args)["replayed"])
        with self.assertRaisesRegex(target.Rejected, "previously used"):
            self.call("update", **dict(args, files={"secrets/entry": BINDING}))
        with self.assertRaisesRegex(target.Rejected, "previously used"):
            self.call("update", **args, partial=True)
        for op, generation in [("start", "beta"), ("rollback", "alpha")]:
            self.call(op, grants=["permit"])
            ledger = json.loads((self.root / "ledger.json").read_text())
            self.assertEqual(ledger["current"]["request_id"], generation)
        self.assertEqual(old.read_bytes(), BINDING)
        self.assertEqual(new.read_bytes(), b"new")

    def test_partial_rejects_changed_private_inventory_before_transfer(self):
        self.deploy(files={"secrets/entry": BINDING, "secrets/other": b"extra"})
        self.call("stop")
        before = (self.root / "ledger.json").read_bytes()
        with patch.object(managed, "_describe", side_effect=AssertionError("expensive scan")):
            for files in ({"secrets/entry": BINDING}, {"secrets/entry": b"new", "secrets/other": b"extra"},
                          {"secrets/entry": BINDING, "secrets/renamed": b"extra"}, {}):
                with self.subTest(files=list(files)), self.assertRaises(target.Rejected):
                    self.update(spec=spec(NEXT), images={NEXT: "archive"}, files=files, dry_run=True)
        self.assertEqual((self.root / "ledger.json").read_bytes(), before)

    def test_update_private_binding_verified_at_activation_and_resume(self):
        self.deploy(request_id="alpha")
        self.call("stop")
        args = dict(spec=spec(NEXT), images={NEXT: "archive", IMAGE: "archive"}, request_id="beta",
                    files={"secrets/entry": b"new"})
        call = managed._call

        def tamper(client, request):
            if request["phase"] == "activate":
                request["files"]["secrets/entry"] = "e30="
            return call(client, request)

        with patch.object(managed, "_call", tamper), self.assertRaisesRegex(target.Rejected, "Private inputs"):
            self.call("update", **args)
        self.assertFalse((self.root / "generations/beta").exists())
        with self.assertRaisesRegex(target.Rejected, "reserved"):
            self.call("update", **dict(args, files={"secrets/entry": BINDING}))
        self.assertEqual(self.call("update", **args)["state"], "STAGED")
        self.assertEqual((self.root / "generations/beta/secrets/entry").read_bytes(), b"new")

    def test_oci_transfer_import_and_resume(self):
        contents = b"shared"
        sha = hashlib.sha256(contents).hexdigest()
        archive = self.archives[IMAGE]
        archive["entries"] = {"blobs/sha256/" + sha: [sha, len(contents)]}
        self.daemon.objects["image"].pop("v1")

        def fake_import(cache, entries, verified):
            pipe = io.BytesIO()
            target.stream_image(cache, entries, verified, pipe)
            pipe.seek(0)
            with tarfile.open(fileobj=pipe) as stream:
                self.assertEqual(stream.extractfile("blobs/sha256/" + sha).read(), contents)
            self.daemon.objects["image"]["v1"] = {"Id": IMAGE}

        def mock_rsync(client, images, missing, key):
            self.assertEqual(list(missing), [IMAGE])
            dest = self.root / "incoming" / key / IMAGE[7:] / missing[IMAGE][0]
            dest.parent.mkdir(parents=True)
            dest.write_bytes(contents)
            return {"sent": 81, "received": 40}
        with patch.object(managed, "_send", side_effect=DevtoolError("interrupted")):
            with self.assertRaises(DevtoolError):
                self.deploy(request_id="resume")
        with patch.object(target, "import_image", fake_import), patch.object(managed, "_send", mock_rsync):
            result = self.deploy(request_id="resume")
            self.assertEqual(result["state"], "READY")
            self.assertEqual(result["rsync_bytes"]["sent"], 81)
        self.apply("clean-cache")
        self.assertEqual((self.root / "cache" / sha).read_bytes(), contents)

    def retired_source(self, contents=b"shared"):
        self.daemon.objects["image"].pop("v1")
        source = self.root.parent / "retired"
        source.mkdir(mode=0o700)
        cache = source / "cache"
        cache.mkdir(mode=0o700)
        sha = hashlib.sha256(contents).hexdigest()
        self.archives[IMAGE]["entries"] = {"blobs/sha256/" + sha: [sha, len(contents)]}
        blob = cache / sha
        blob.write_bytes(contents)
        blob.chmod(0o644)
        ledger = dict(schema=1, project="previous", root=str(source), owner="f" * 32, state="RETIRED",
                      retired={"blobs": {IMAGE: [sha]}})
        target.publish(source / "ledger.json", json.dumps(ledger).encode())
        return source, blob

    def test_retired_cache_only_sends_unmatched_entries_and_resumes_without_source(self):
        source, blob = self.retired_source()
        ledger = (source / "ledger.json").read_bytes()
        other = b"not in retirement receipt"
        sha = hashlib.sha256(other).hexdigest()
        (source / "cache" / sha).write_bytes(other)
        self.archives[IMAGE]["entries"]["manifest.json"] = [sha, len(other)]
        options = dict(request_id="reuse", cache_from=source)
        self.deploy(dry_run=True, **options)
        self.assertFalse(self.root.exists())
        with patch.object(managed, "_send", side_effect=DevtoolError("interrupted")) as send:
            with self.assertRaises(DevtoolError):
                self.deploy(**options)
        self.assertEqual(send.call_args.args[2], {IMAGE: ["manifest.json"]})
        self.assertEqual((source / "ledger.json").read_bytes(), ledger)
        duplicate = self.root / "cache" / blob.name
        self.assertFalse(blob.samefile(duplicate))
        self.assertEqual(duplicate.read_bytes(), blob.read_bytes())
        source.rename(source.with_name("moved"))

        def transfer(client, images, missing, key):
            self.assertEqual(missing, {IMAGE: ["manifest.json"]})
            (self.root / "incoming" / key / IMAGE[7:] / "manifest.json").write_bytes(other)
            return {"sent": 70, "received": 19}

        def load(*args):
            self.daemon.objects["image"]["v1"] = {"Id": IMAGE}
            return IMAGE

        with patch.object(managed, "_send", transfer), patch.object(target, "load", load):
            result = self.deploy(**options)
        self.assertEqual(result["state"], "READY")
        self.assertEqual(result["cache_from_bytes"], len(b"shared"))
        self.assertEqual(result["rsync_bytes"], {"sent": 70, "received": 19})
        self.assertEqual((self.root / "cache" / sha).read_bytes(), other)

    def test_retired_cache_rejects_invalid_sources_before_reserving(self):
        source, _ = self.retired_source()
        link = source.with_name("link")
        link.symlink_to(source)
        for path in (link, self.root.parent, self.root, self.root / "sub", source / "absent"):
            with self.subTest(path=path), self.assertRaises(target.Rejected):
                self.deploy(cache_from=path)
        ledger = source / "ledger.json"
        doc = json.loads(ledger.read_bytes())
        for change in ({"state": "READY"}, {"pending": {}}, {"transfer": {"request_id": "other"}},
                       {"project": APP}, {"root": "/other"}, {"owner": ""}, {"retired": {}}):
            ledger.write_text(json.dumps({**doc, **change}))
            with self.subTest(change=change), self.assertRaises(target.Rejected):
                self.deploy(cache_from=source)
        ledger.write_text(json.dumps(doc))
        source.chmod(0o755)
        with self.assertRaises(target.Rejected):
            self.deploy(cache_from=source)
        self.assertFalse(self.root.exists())

    def test_retired_cache_rejects_corrupt_and_unsafe_files_without_publishing(self):
        source, blob = self.retired_source()
        original = blob.with_name("original")
        blob.rename(original)
        for key, create in (
            ("link", lambda: blob.symlink_to(original)),
            ("hardlink", lambda: blob.hardlink_to(original)),
            ("pipe", lambda: os.mkfifo(blob)),
            ("digest", lambda: blob.write_bytes(b"tamper")),
            ("size", lambda: blob.write_bytes(b"short")),
        ):
            create()
            if key in ("size", "digest"):
                blob.chmod(0o600)
            with self.subTest(key=key), self.assertRaises(target.Rejected):
                self.deploy(cache_from=source, request_id=key)
            self.assertEqual(list((self.root / "cache").iterdir()), [])
            self.assertEqual(self.call("status")["transfer"], key)
            self.apply("cancel-transfer", request_id=key)
            blob.unlink()
        with patch.object(managed, "_send", side_effect=DevtoolError("missing")) as send:
            with self.assertRaises(DevtoolError):
                self.deploy(cache_from=source)
            self.assertEqual(send.call_args.args[2], {IMAGE: ["blobs/sha256/" + blob.name]})

    def test_private_paths_and_preflight(self):
        for field in ({"network_mode": "host"}, {"volumes": ["./data/../dir:/etc:rw"]},
                      {"volumes": ["./secrets/key:/secret:rw"]}, {"build": "."}):
            declaration = spec()
            declaration["compose"]["services"]["api"].update(field)
            with self.assertRaises(target.Rejected):
                target.validate(declaration)
        if hasattr(os, "sched_getaffinity"):
            cpu = str(min(os.sched_getaffinity(0)))
            declaration = spec()
            declaration["compose"]["services"]["api"]["cpuset"] = cpu
            self.daemon.objects["container"]["other"] = {"Id": "other", "HostConfig": {"CpusetCpus": cpu}}
            with self.assertRaises(target.Rejected):
                target.preflight(declaration, set())
        with self.assertRaises(target.Rejected):
            target.validate_private(spec(), {"secrets/../escape": b"foo", "secrets/entry": b"ok"})

    def test_unknown_and_recovery(self):
        self.deploy()
        self.call("stop")
        self.update(spec=spec(NEXT), images={NEXT: "archive"})
        self.assertEqual(self.apply("recover")["state"], "STOPPED")
        self.update(spec=spec(NEXT), images={NEXT: "archive"})
        self.daemon.fail = True
        with self.assertRaises(target.Rejected):
            self.call("start", grants=["permit"])
        self.assertEqual(self.call("status")["pending"], "start")
        self.daemon.fail = False
        self.assertEqual(self.apply("recover")["current"], RELEASE)

    def fail_first_install(self):
        self.daemon.fail = True
        with self.assertRaisesRegex(target.Rejected, "check failed"):
            self.deploy(request_id="failed")
        self.daemon.fail = False
        self.assertEqual(self.call("status")["pending"], "deploy")

    def test_recovered_install_keeps_data_and_requires_same_inputs(self):
        self.daemon.objects["image"].pop("v1")

        def load(root, key, archive, verified):
            self.daemon.objects["image"][archive["tag"]] = {"Id": key}
            return key

        with patch.object(target, "load", load):
            self.fail_first_install()
        saved = json.loads((self.root / "ledger.json").read_bytes())
        self.assertEqual(saved["tags"], {"v1": IMAGE})
        self.assertIn("files", saved["pending"]["candidate"])
        marker = self.root / "data/db/marker"
        marker.write_bytes(b"preserve")
        volume = self.daemon.objects["volume"]["stack_store"]
        with self.assertRaises(target.Rejected):
            self.deploy(request_id="retry")
        self.assertEqual(self.apply("recover")["state"], "EMPTY")
        self.assertIs(self.daemon.objects["volume"]["stack_store"], volume)
        with self.assertRaises(target.Rejected):
            self.deploy(request_id="retry", files={"secrets/entry": b"changed"})
        with self.assertRaises(target.Rejected):
            self.call("deploy", spec=spec(NEXT), grants=["permit"], images={IMAGE: "a", NEXT: "b"},
                      files={"secrets/entry": BINDING})
        self.assertEqual(self.deploy(request_id="retry")["observed_state"], "READY")
        self.assertIs(self.daemon.objects["volume"]["stack_store"], volume)
        self.assertEqual(marker.read_bytes(), b"preserve")
        self.assertFalse(json.loads((self.root / "ledger.json").read_bytes()).get("failed"))

    def test_failed_install_detects_missing_or_replaced_state(self):
        self.fail_first_install()
        volumes = self.daemon.objects["volume"]
        original = volumes.pop("stack_store")
        with self.assertRaises(target.Rejected):
            self.call("recover")
        volumes["stack_store"] = original
        self.apply("recover")
        volumes.pop("stack_store")
        with self.assertRaises(target.Rejected):
            self.deploy(dry_run=True)
        for change in ({"CreatedAt": "new"}, {"Labels": {}}):
            volumes["stack_store"] = {**original, **change}
            with self.assertRaises(target.Rejected):
                self.deploy(dry_run=True)
        volumes["stack_store"] = original
        directory = self.root / "data/db"
        directory.rename(self.root / "data/old")
        with self.assertRaises(target.Rejected):
            self.deploy(dry_run=True)
        directory.mkdir(mode=0o700)
        with self.assertRaises(target.Rejected):
            self.deploy(dry_run=True)

    def test_failed_install_allows_only_uncreated_volumes_to_be_created(self):
        declaration = spec()
        declaration["compose"]["volumes"]["other"] = {}
        args = dict(spec=declaration, grants=["permit"], files={"secrets/entry": BINDING}, images={IMAGE: "archive"})
        volumes = self.daemon.objects["volume"]

        def incomplete(folder, record, project, owner):
            self.daemon.command([*target.compose_command(folder, project), "up"])
            volumes.pop("stack_other")
            raise target.Rejected("incomplete compose")

        with patch.object(target, "start", incomplete):
            with self.assertRaisesRegex(target.Rejected, "incomplete compose"):
                self.call("deploy", request_id="failed", **args)
        self.apply("recover")
        self.assertEqual(set(volumes), {"stack_store"})
        volumes["stack_other"] = {"Name": "stack_other", "Labels": {}}
        with self.assertRaises(target.Rejected):
            self.call("deploy", dry_run=True, **args)
        volumes.pop("stack_other")
        self.assertEqual(self.call("deploy", request_id="retry", **args)["observed_state"], "READY")
        self.assertEqual(set(volumes), {"stack_store", "stack_other"})

    def test_first_activation_needs_a_complete_recovery_receipt(self):
        self.fail_first_install()
        ledger = self.root / "ledger.json"
        state = json.loads(ledger.read_bytes())
        del state["pending"]["retained"]
        ledger.write_text(json.dumps(state))
        with self.assertRaises(target.Rejected):
            self.call("recover")
        self.assertIn("stack_store", self.daemon.objects["volume"])
        self.assertEqual(self.call("status")["pending"], "deploy")

    def test_reservation_and_cache(self):
        with patch.object(managed, "_send", side_effect=DevtoolError("unavailable")):
            with self.assertRaises(DevtoolError):
                self.deploy(request_id="first")
        self.assertEqual(self.call("status")["transfer"], "first")
        with self.assertRaises(target.Rejected):
            self.deploy(request_id="second")
        self.apply("cancel-transfer", request_id="first")
        self.deploy(request_id="second")
        cache = self.root / "cache"
        (cache / RELEASE).write_bytes(b"unused")
        (cache / "other").write_bytes(b"keep")
        self.apply("clean-cache")
        self.assertFalse((cache / RELEASE).exists())
        self.assertTrue((cache / "other").exists())
        self.assertFalse(self.call("clean-images")["tags"])

    def test_device_directory_requires_identity_and_grants(self):
        item = spec()
        row = item["compose"]["services"]["api"]
        mount = "/dev/synthetic/bus:/dev/synthetic/bus:rw"
        row["volumes"] = [mount]
        with self.assertRaises(target.Rejected):
            target.validate(item)
        for op in ("deploy", "update", "start", "recover", "rollback", "restore-retired"):
            item["required"][op] = ["hardware"]
        target.validate(item)
        with patch.object(Path, "is_dir", return_value=True):
            with patch.object(Path, "resolve", return_value=Path("/dev/synthetic/bus")):
                bind = target.device_directory(mount, item, online=True)
                self.assertFalse(bind["bind"]["create_host_path"])
                self.assertFalse(bind["read_only"])
            with patch.object(Path, "resolve", return_value=Path("/linked")):
                with self.assertRaises(target.Rejected):
                    target.device_directory(mount, item, online=True)
        for bad in ("/dev:/dev:rw", "/dev/shm:/dev/shm:rw", "/dev/test:/other:ro",
                    "/dev/../etc:/dev/../etc:ro", "/dev/test:/dev/test", "/etc:/etc:rw"):
            row["volumes"] = [bad]
            with self.assertRaises(target.Rejected):
                target.validate(item)

    def test_verified_sibling_scope(self):
        socket = SimpleNamespace(st_mode=stat.S_IFSOCK, st_uid=0)
        info = {"CgroupDriver": "systemd", "CgroupVersion": "2",
                "SecurityOptions": ["name=cgroupns"], "NCPU": 2, "CPUSet": True}
        with patch.dict(os.environ, {}, clear=True), patch.object(Path, "lstat", return_value=socket), \
                patch.object(Path, "resolve", return_value=Path("/sys/fs/cgroup/system.slice")), \
                patch.object(Path, "read_text", side_effect=["cpu cpuset", "0-31"]), \
                patch.object(target, "command", side_effect=["unix:///var/run/docker.sock", json.dumps(info)]):
            target.check_system_slice({3, 5})
        item = spec()
        item["compose"]["services"]["api"]["cpuset"] = "3-5"
        with patch.object(os, "sched_getaffinity", return_value={0, 1}), \
                patch.object(target, "check_system_slice") as check:
            target.preflight(item, set())
            check.assert_called_with({3, 4, 5})
            folder = self.root / "generations" / "fixture"
            target.secure(folder)
            target.publish(folder / "secrets/entry", b"{}")
            record = {"spec": item, "request_id": "fixture", "ids": {"init": IMAGE, "api": IMAGE}}
            target.compose_file(folder, record, APP, "fixture")
            compose = json.loads((folder / "compose.json").read_text())
            self.assertEqual(compose["services"]["api"]["cgroup_parent"], "system.slice")
            self.assertNotIn("cgroup_parent", compose["services"]["init"])
            self.daemon.objects["container"]["other"] = {"Id": "other", "HostConfig": {"CpusetCpus": "4"}}
            with self.assertRaises(target.Rejected):
                target.preflight(item, set())

    def test_fail_closed_cpu_evidence(self):
        socket = SimpleNamespace(st_mode=stat.S_IFSOCK, st_uid=0)
        info = {"CgroupDriver": "systemd", "CgroupVersion": "2", "SecurityOptions": ["name=cgroupns"]}
        with patch.dict(os.environ, {}, clear=True), patch.object(Path, "lstat", return_value=socket), \
                patch.object(Path, "resolve", return_value=Path("/sys/fs/cgroup/system.slice")):
            for endpoint, delta, evidence in (
                    ("tcp://example.invalid", {}, []),
                    ("unix:///var/run/docker.sock", {"SecurityOptions": ["name=rootless"]}, []),
                    ("unix:///var/run/docker.sock", {"SecurityOptions": None}, []),
                    ("unix:///var/run/docker.sock", {"CgroupVersion": "1"}, []),
                    ("unix:///var/run/docker.sock", {"CgroupDriver": "cgroupfs"}, []),
                    ("unix:///var/run/docker.sock", {"CPUSet": False}, []),
                    ("unix:///var/run/docker.sock", {}, [PermissionError()]),
                    ("unix:///var/run/docker.sock", {}, ["cpuset", "0-3"])):
                with patch.object(target, "command", side_effect=[endpoint, json.dumps({**info, **delta})]), \
                        patch.object(Path, "read_text", side_effect=evidence), self.assertRaises(target.Rejected):
                    target.check_system_slice({4})
            with patch.dict(os.environ, {"DOCKER_HOST": "tcp://example.invalid"}), self.assertRaises(target.Rejected):
                target.check_system_slice({4})

    def test_post_start_effective_cpus(self):
        row = {"Id": RELEASE, "State": {"Pid": 123},
               "HostConfig": {"CpusetCpus": "4,5", "CgroupParent": "system.slice"}}
        path = "0::/system.slice/docker-" + RELEASE + ".scope"
        with patch.object(Path, "read_text", side_effect=[path, "4-5"]):
            target.check_placement(row, "4-5")
        for evidence in ([path, "4"], ["0::/other"], [PermissionError()]):
            with patch.object(Path, "read_text", side_effect=evidence), self.assertRaises(target.Rejected):
                target.check_placement(row, "4-5")

    def test_refuse_conflicts(self):
        with self.assertRaises(target.Rejected):
            self.call("deploy", spec=spec())
        for row in [{"known_networks": ["10.10.0.0/16"]}, {"min_free_bytes": 2**64}]:
            with self.assertRaises(target.Rejected):
                self.call("deploy", spec={**spec(), **row}, grants=["permit"], images={IMAGE: "archive"})
        self.daemon.objects["container"]["worker"] = {"Name": "worker"}
        with self.assertRaises(target.Rejected):
            self.deploy()
        fd = os.open(Path.home(), os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(target.Rejected):
                self.call("status")
        finally:
            os.close(fd)


class DeliveryTests(unittest.TestCase):
    def test_docker_inspect_exact_misses(self):
        for kind, message in (
            ("network", "network demo_radio not found"),
            ("volume", "get demo_radio: no such volume"),
            ("image", "No such image: demo_radio"),
            ("container", "No such container: demo_radio"),
        ):
            result = subprocess.CompletedProcess([], 1, b"[]\n", f"Error response from daemon: {message}\n".encode())
            with self.subTest(kind=kind), patch.object(target.subprocess, "run", return_value=result):
                self.assertIsNone(target.inspect(kind, "demo_radio"))
                with self.assertRaises(target.Rejected):
                    target.inspect(kind, "other")
        result = subprocess.CompletedProcess([], 1, b"", b"Error: No such network: demo_radio\n")
        with patch.object(target.subprocess, "run", return_value=result):
            self.assertIsNone(target.inspect("network", "demo_radio"))

    def test_docker_inspect_failures_are_not_absence(self):
        missing = b"Error response from daemon: network demo_radio not found\n"
        for rc, out, err in (
            (1, b"", b"Cannot connect to daemon: dial unix /private: no such file or directory"),
            (1, b"", b"Error response from daemon: get demo_radio: no such volume"),
            (1, b"", b"Error response from daemon: network demo_radio not found: permission denied"),
            (1, b"", b"permission denied\n" + missing),
            (1, b"[{}]", missing),
            (125, b"", missing),
            (0, b"", b""),
        ):
            result = subprocess.CompletedProcess([], rc, out, err)
            with self.subTest(rc=rc, err=err), patch.object(target.subprocess, "run", return_value=result):
                with self.assertRaisesRegex(target.Rejected, "^Target network inspection failed$"):
                    target.inspect("network", "demo_radio")

    def test_cached_members_are_selected_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            key = payload(directory / "payload")
            item = managed._describe(key, directory / "payload")
            missing, size, verified = target.cached_files(directory, {key: item, NEXT: item})
            self.assertEqual(verified, {})
            self.assertEqual(set(missing), {key})
            self.assertGreater(size, 0)
            (directory / "cache").mkdir()
            for name, (sha, _) in item["entries"].items():
                (directory / "cache" / sha).write_bytes((directory / "payload" / name).read_bytes())
            with patch.object(target, "checksum", wraps=target.checksum) as checksum:
                missing, size, verified = target.cached_files(directory, {key: item, NEXT: item})
                self.assertEqual((missing, size), ({}, 0))
                with (patch.object(target, "imported", side_effect=[None, None, key]),
                      patch.object(target, "import_image") as docker):
                    self.assertEqual(target.load(directory, key, item, verified), key)
                    docker.assert_called_once()
                self.assertEqual(checksum.call_count, len(verified))
            original = directory / "cache" / key[7:]
            other = directory / "changed"
            other.write_bytes(b"x" * original.stat().st_size)
            os.utime(other, ns=(original.stat().st_atime_ns, original.stat().st_mtime_ns))
            other.replace(original)
            with (patch.object(target, "imported", return_value=None), patch.object(target, "import_image") as docker,
                  self.assertRaisesRegex(target.Rejected, "cache changed")):
                target.load(directory, key, item, verified)
            docker.assert_not_called()
            (directory / "cache" / key[7:]).write_bytes(b"bad")
            with self.assertRaises(target.Rejected):
                target.cached_files(directory, {key: item})

    def test_failed_stream_stops_docker_and_cancels_deadline(self):
        for status in (None, 1):
            with (self.subTest(status=status), patch.object(target.subprocess, "Popen") as popen,
                  patch.object(target.threading, "Timer") as timer, patch.object(target, "stream_image") as stream):
                proc = popen.return_value.__enter__.return_value
                proc.poll.return_value = proc.wait.return_value = status
                if status is None:
                    stream.side_effect = BrokenPipeError()
                with self.assertRaisesRegex(target.Rejected, "Image import failed"):
                    target.import_image(None, {}, {})
                self.assertEqual(popen.call_args.args[0], ["docker", "image", "load"])
                self.assertEqual(proc.kill.call_count, int(status is None))
                timer.return_value.cancel.assert_called_once()
                popen.return_value.__exit__.assert_called_once()

    def test_capacity_reserves_cache_delta_and_engine_import_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            images = {IMAGE: {"entries": {"index.json": ["1" * 64, 100]}, "allocation": 300}}
            with (patch.object(target, "command", return_value=json.dumps({"DockerRootDir": tmp})),
                  patch.object(target.shutil, "disk_usage") as usage):
                usage.return_value.free = 427
                result = target.capacity(root, {"min_free_bytes": 20}, 7, images)
                self.assertEqual((result["staging_bytes"], result["image_bytes"]), (27, 400))
                usage.return_value.free -= 1
                with self.assertRaisesRegex(target.Rejected, "Insufficient"):
                    target.capacity(root, {"min_free_bytes": 20}, 7, images)

    def test_storage_identity_and_root_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            extra = str(Path(tmp) / "runtime")
            Path(extra).mkdir()
            info = {"ID": "daemon", "DockerRootDir": tmp, "Driver": "overlayfs",
                    "DriverStatus": [["driver-type", "io.containerd.snapshotter.v1"]],
                    "ContainerdCommit": {"ID": "rev"}}
            declaration = {"schema": 1, "daemon_id": "daemon", "docker_root": tmp,
                           "driver": "overlayfs", "driver_type": "io.containerd.snapshotter.v1",
                           "containerd_commit": "rev", "containerd_root": extra, "storage_roots": [tmp, extra]}
            self.assertEqual(target.storage_roots(info, {"docker_storage": declaration}),
                             [Path(tmp), Path(extra)])
            for changed in ({"daemon_id": "changed"}, {"storage_roots": [tmp]}, {"driver": "other"}):
                with self.assertRaises(target.Rejected):
                    target.storage_roots(info, {"docker_storage": {**declaration, **changed}})

    def test_worker_protocol_no_install(self):
        run = subprocess.run
        with tempfile.TemporaryDirectory() as tmp:
            def local(args, **kwargs):
                self.assertEqual(args[0], "ssh")
                self.assertNotIn("opaque-grant", args[-1])
                kwargs["env"]["HOME"] = tmp
                return run(["sh", "-c", args[-1]], **kwargs)
            with patch.object(managed.subprocess, "run", local):
                result = managed.run("status", host="dev@example.invalid", root=Path(tmp) / "remote",
                                     project="local", grants=["opaque-grant"])
                self.assertEqual(result["state"], "EMPTY")
