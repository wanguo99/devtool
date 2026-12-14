"""Sealed schema 2 firmware, verified without any source checkout or Docker daemon."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from graphlib import TopologicalSorter

from .. import __version__
from ..runtime.device_fields import REFERENCE, validate_fields
from ..model import DevtoolError
from ..runtime.output import secure_child
from .identity import digest_file
from .release_files import (canonical_digest, checked_inventory, file_set, finish, key, read, reference,
                            referenced, require, sha, write)
from .release_oci import export_image, verify_image


FIELDS = {"schema", "kind", "architecture", "platform", "topology", "runtime_contract",
          "scope", "release_id", "created_at", "build", "images", "components", "deploy",
          "compatibility", "services", "sources", "content_sha256", "test_only", "fixture",
          "deployment_sha256"}
INPUT_ERRORS = (ValueError, AttributeError, KeyError, IndexError, TypeError, OSError, RecursionError)


def _public_inputs(deploy):
    public = validate_fields(deploy)

    def check(value):
        if isinstance(value, dict):
            for name, item in value.items():
                require("{{" not in name and "}}" not in name, "dynamic deployment key")
                check(item)
        elif isinstance(value, list):
            for item in value:
                check(item)
        elif isinstance(value, str):
            plain = REFERENCE.sub("", value)
            require(all(match[1] in public for match in REFERENCE.finditer(value))
                    and "{{" not in plain and "}}" not in plain and "\0" not in value,
                    "invalid deployment placeholder")
        else:
            require(type(value) in (bool, int), "invalid deployment field value")
    check(deploy)


def _deployment(deploy, topology, services):
    mandatory = {"schema", "project", "profile", "root", "tasks"}
    optional = {"networks", "volumes", "public", "files", "required"}
    require(mandatory <= deploy.keys() <= mandatory | optional
            and type(deploy["schema"]) is int and deploy["schema"] == 1
            and deploy["profile"] == topology and re.fullmatch("[a-z0-9][a-z0-9_-]*", deploy["project"])
            and re.fullmatch(r"/[A-Za-z0-9_./-]+", deploy["root"]) and not deploy["root"].startswith("//")
            and str(Path(deploy["root"])) == deploy["root"] and ".." not in Path(deploy["root"]).parts,
            "invalid deployment declaration")
    _public_inputs(deploy)
    for group in ("networks", "volumes", "required"):
        require(isinstance(deploy.get(group, {}), dict), "invalid deployment group")
    for operation, grants in deploy.get("required", {}).items():
        key(operation)
        require(isinstance(grants, list) and grants and len(set(grants)) == len(grants)
                and all(key(name) for name in grants), "invalid deployment grants")
    tasks = deploy["tasks"]
    require(tasks and tasks.keys() == services.keys(), "service mapping differs from deployment")
    ordinary = {services[name] for name, task in tasks.items() if not task.get("oneshot")}
    graph = TopologicalSorter()
    for name, task in tasks.items():
        key(name)
        key(services[name])
        require({"commands", "container"} <= task.keys() <=
                {"commands", "container", "check", "dependencies", "image_key", "oneshot"},
                "invalid deployment task fields")
        if "image_key" in task or "oneshot" in task:
            require(task["oneshot"] is True and task["image_key"] == services[name] in ordinary,
                    "invalid one-shot image")
        require(isinstance(task["commands"], list) and len(task["commands"]) == 1,
                "expected a single service command")
        for argv in [*task["commands"], *([task["check"]] if "check" in task else [])]:
            require(isinstance(argv, list) and argv and all(isinstance(word, str) and word for word in argv),
                    "invalid service arguments")
        require(not task["container"].keys() & {"image", "command", "entrypoint", "build", "depends_on",
                                                "env_file", "label_file", "extends", "pull_policy"},
                "unmanaged container option")
        deps = task.get("dependencies", [])
        require(isinstance(deps, list) and len(set(deps)) == len(deps) and set(deps) <= tasks.keys(),
                "invalid deployment dependencies")
        graph.add(name, *deps)
    graph.prepare()


def _identity(image):
    return {k: image[k] for k in ("build_id", "manifest_digest", "config_digest")}


def _binding(doc):
    return {name: doc[name] for name in ("services", "platform", "architecture", "topology", "runtime_contract")}


def _verify_sources(image, doc, files, members):
    sources = referenced(image, files, doc["sources"], "sources.json")
    members.add("sources.json")
    require(sources["schema"] == 1 and sources["components"].keys() == doc["components"].keys(),
            "invalid source mapping")
    components = {}
    for name, ref in doc["components"].items():
        path = f"components/{key(name)}.json"
        members.add(path)
        row = referenced(image, files, ref, path)
        key(row["build_id"])
        sha(row["target_sha256"])
        require(row["schema"] == 1 and row["component"] == name and row["architecture"] == doc["architecture"]
                and row["platform"] == doc["platform"] and isinstance(row["sources"], dict)
                and row["sources"] == sources["components"][name], "component identity differs")
        require(type(row["test_only"]) is bool and (not row["test_only"] or doc["test_only"]),
                "test-only restriction dropped")
        if "runtime_layer_sha256" in row:
            sha(row["runtime_layer_sha256"])
        slots = {s for s, item in doc["images"].items() if item["component"] == name}
        require(slots and isinstance(row["images"], list) and len(row["images"]) == len(slots)
                and slots == set(row["images"]) and all(doc["images"][s]["build_id"] == row["build_id"] for s in slots),
                "invalid component image assignment")
        components[name] = row
    return components


def _check(image, approved, payloads=None):
    image = Path(image).absolute()
    doc = read(image / "manifest.json", sha(approved))
    require(doc.keys() == FIELDS and type(doc["schema"]) is int and doc["schema"] == 2
            and doc["kind"] == "firmware", "expected schema 2 firmware")
    for field in ("release_id", "platform", "topology", "runtime_contract"):
        key(doc[field])
    require(doc["architecture"] in ("amd64", "arm64") and type(doc["test_only"]) is bool
            and type(doc["fixture"]) is bool, "invalid platform or safety restriction")
    mandatory = {"profile_sha256", "tool_identity", "tool_version", "devtool_version", "engine"}
    build = doc["build"]
    require(mandatory <= build.keys() <= mandatory | {"selected_inputs", "retained_runtime_layers"}
            and build["engine"]["version"] == build["devtool_version"], "invalid producer")
    sha(build["profile_sha256"])
    sha(build["engine"]["sha256"])
    sha(build["engine"]["release_sha256"])
    _deployment(doc["deploy"], doc["topology"], doc["services"])
    require(doc["deployment_sha256"] == canonical_digest(doc["deploy"]), "deployment digest differs")
    retained = doc["compatibility"].get("retained_images", {})
    require((doc["scope"] == "complete" and doc["compatibility"] == {}) or
            (doc["scope"] == "partial" and retained and set(doc["compatibility"]) == {"retained_images"}),
            "invalid package scope")
    images = doc["images"]
    require(images and not (images.keys() & retained.keys())
            and images.keys() | retained.keys() == set(doc["services"].values()), "image closure differs")
    for row in retained.values():
        key(row["build_id"])
        require(row == _identity(row) and all(re.fullmatch("sha256:[a-f0-9]{64}", row[k])
                                             for k in ("manifest_digest", "config_digest")), "invalid retained image")
    layers = build.get("retained_runtime_layers", {})
    require(layers.keys() <= retained.keys() and all(sha(v) for v in layers.values()), "invalid retained layers")
    files = checked_inventory(image, doc, approved)
    members = set()
    components = _verify_sources(image, doc, files, members)
    for slot, item in images.items():
        key(item["build_id"])
        require(item["component"] is None or item["component"] in components, "unknown image component")
        members.update(verify_image(image, files, key(slot), item, doc["architecture"], payloads))
    require(members == files.keys(), "unexpected firmware files")
    return doc, components


def _layers(manifest, components, slots):
    return {slot: row["runtime_layer_sha256"] for slot in slots
            if "runtime_layer_sha256" in (row := components.get(manifest["images"][slot]["component"], {}))}


def _parent(doc, base, components):
    retained = doc["compatibility"]["retained_images"]
    require(base["scope"] == "complete" and _binding(base) == _binding(doc)
            and doc["deployment_sha256"] == base["deployment_sha256"] and base["fixture"] == doc["fixture"]
            and (doc["test_only"] or not base["test_only"]), "incompatible update parent")
    require(all(row == _identity(base["images"][slot]) for slot, row in retained.items())
            and doc["build"].get("retained_runtime_layers", {}) == _layers(base, components, retained),
            "retained image or runtime layer differs")


class Verification:
    """One delivery operation. Never persist approvals or reuse them across invocations."""

    def __init__(self):
        self._releases = {}
        self._payloads = {}

    def check(self, image, approved):
        path = Path(image).absolute()
        if path not in self._releases:
            before = file_set(path)
            payloads = {}
            data = _check(path, approved, payloads)
            require(file_set(path) == before, "release changed during verification")
            self._releases[path] = (approved, before, data)
            self._payloads.update(payloads)
        else:
            self.assert_current()
        original, _, data = self._releases[path]
        require(original == approved, "release approval differs")
        return deepcopy(data)

    def assert_current(self):
        for path, (_, expected, _) in self._releases.items():
            require(file_set(path) == expected, "release changed after verification")

    def payload(self, folder, config):
        row = self._payloads.get(folder)
        require(row and row["config"] == config, "unverified OCI payload or image identity")
        return deepcopy(row)


def verify(image, *, expected_root, purpose="inspect", existing=None, existing_root=None, verification=None):
    """Require an independent root approval. Never execute anything from the release."""
    try:
        require(purpose in {"inspect", "install", "update"}, "invalid verification purpose")
        check = verification.check if verification is not None else _check
        doc, _ = check(image, expected_root)
        if doc["scope"] == "partial" and purpose == "update":
            require(existing is not None and existing_root is not None, "partial update needs an approved parent")
            _parent(doc, *check(existing, existing_root))
        else:
            require(purpose != "install" or doc["scope"] == "complete", "cannot install partial firmware")
            require(existing is None and existing_root is None, "unexpected parent package")
        return doc
    except DevtoolError:
        raise
    except INPUT_ERRORS as exc:
        raise DevtoolError("invalid firmware inputs") from exc


def _engine():
    # In source mode identify the package by its own modules, not the interpreter.
    if getattr(sys, "frozen", False):
        digest = digest_file(Path(sys.executable))
    else:
        package = Path(__file__).resolve().parents[1]
        digest = canonical_digest({p.relative_to(package).as_posix(): digest_file(p)
                                   for p in package.rglob("*.py") if p.is_file()})
    identity = {"version": __version__, "content_sha256": digest}
    return {"devtool_version": __version__, "tool_version": __version__, "tool_identity": identity,
            "engine": {"sha256": digest, "version": __version__, "release_sha256": canonical_digest(identity)}}


def _member(slot, image, component, firmware, expected_layers, expected_auxiliary, expected_bases):
    if "members" in firmware:
        require(firmware["members"][slot].get("task") == image["component"], "firmware member task differs")
    if expected_auxiliary is not None:
        if image["component"] is None:
            require(expected_auxiliary.get(slot) == image["source_ref"], "auxiliary source differs")
        else:
            require(slot not in expected_auxiliary, "expected auxiliary image")
    if image["component"] is not None:
        require(expected_bases and slot in expected_bases and
                expected_bases[slot] == component.get("base_image"), "component base image differs")
    if expected_layers is not None:
        require(expected_layers.get(slot) == component.get("runtime_layer_sha256"), "runtime layer differs")


def _assemble(root, build_id, deployment, firmware, architecture, platform, profile_sha256, images,
              components, reuse, reuse_roots, retain_from, retain_root, test_only, expected_layers,
              expected_auxiliary, expected_bases):
    services = dict(firmware["services"])
    for name, task in deployment["tasks"].items():
        if task.get("oneshot"):
            require(name not in services, "one-shot tasks must reference a declared image")
            services[name] = task["image_key"]
    _deployment(deployment, firmware["topology"], services)
    binding = dict(services=services, topology=firmware["topology"], runtime_contract=firmware["runtime_contract"],
                   platform=platform, architecture=architecture)
    required = set(services.values())
    included = images.keys() | reuse.keys()
    missing = required - included
    require(included and included <= required and not images.keys() & reuse.keys()
            and components.keys() <= images.keys(),
            "invalid, duplicated or missing firmware inputs")
    require(reuse_roots.keys() == reuse.keys(), "each reused image requires an explicit approved root")
    for approval in reuse_roots.values():
        sha(approval)
    require(bool(missing) == (retain_from is not None) == (retain_root is not None),
            "partial releases require an approved parent and complete releases forbid one")
    manifest = dict(binding, schema=2, kind="firmware", release_id=build_id,
                    created_at=datetime.now(timezone.utc).isoformat(), fixture=False, test_only=test_only,
                    scope="partial" if missing else "complete", compatibility={},
                    build=dict(_engine(), profile_sha256=profile_sha256),
                    deploy=deployment, deployment_sha256=canonical_digest(deployment), components={}, images={})
    sources = {"schema": 1, "components": {}}
    verified = {}

    def load(location, approved):
        path = Path(location).absolute()
        if path not in verified:
            doc, rows = _check(path, approved)
            require(_binding(doc) == binding and not doc["fixture"], "incompatible image source")
            verified[path] = (approved, doc, rows)
        ref, doc, rows = verified[path]
        require(ref == approved, "source package approval differs")
        manifest["test_only"] |= doc["test_only"]
        return doc, rows

    if missing:
        base, rows = load(retain_from, retain_root)
        require(base["scope"] == "complete", "retained images must come from a complete package")
        require(base["build"]["profile_sha256"] == profile_sha256 and base["build"]["engine"] == manifest["build"]["engine"],
                "parent build profile or engine differs; run a full build")
        retained = {}
        for slot in missing:
            image = base["images"][slot]
            _member(slot, image, rows.get(image["component"], {}), firmware, expected_layers, expected_auxiliary, expected_bases)
            retained[slot] = _identity(image)
        manifest["compatibility"]["retained_images"] = retained
        manifest["build"]["retained_runtime_layers"] = _layers(base, rows, missing)
        _parent(manifest, base, rows)

    for slot in sorted(included):
        key(slot)
        if slot in reuse:
            doc, rows = load(reuse[slot], reuse_roots[slot])
            image = doc["images"][slot]
            row = rows.get(image["component"], {})
            source = Path(reuse[slot]).absolute() / "oci" / slot
            shutil.copytree(source, root / "oci" / slot, symlinks=True)
        else:
            row = components.get(slot, {})
            if slot in components:
                key(row["component"])
                key(row["build_id"])
                sha(row["target_sha256"])
                require(type(row["test_only"]) is bool and isinstance(row["sources"], dict), "invalid component")
            image = export_image(root, slot, images[slot], architecture, row.get("build_id", build_id),
                                 row.get("component"))
        _member(slot, image, row, firmware, expected_layers, expected_auxiliary, expected_bases)
        manifest["images"][slot] = image
        if row:
            name = key(row["component"])
            require(name not in manifest["components"], "repeated firmware component")
            manifest["test_only"] |= row["test_only"]
            path = f"components/{name}.json"
            write(root / path, dict(row, schema=1, images=[slot], platform=platform, architecture=architecture))
            manifest["components"][name] = reference(root, path)
            sources["components"][name] = row["sources"]
    write(root / "sources.json", sources)
    manifest["sources"] = reference(root, "sources.json")
    approved = finish(root, manifest)
    verify(root, expected_root=approved)
    return approved


def _save_record(path, record):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        json.dump(record, stream, sort_keys=True, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)


def seal(output, build_id, *, deployment, firmware, architecture, platform, profile_sha256, images,
         components, reuse=None, reuse_roots=None, retain_from=None, retain_root=None, test_only=False,
         expected_layers=None, expected_auxiliary=None, expected_bases=None):
    """Stage one attempt, verify the bytes, then publish by directory rename."""
    base = Path(output).absolute()
    state = secure_child(base / "state" / "firmware" / key(build_id))
    destination = secure_child(base / "image") / build_id
    receipt = state / "attempt.json"
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        record = {"release_id": build_id, "profile_sha256": sha(profile_sha256),
                  "started_at_ns": time.time_ns(), "state": "BUILDING"}
        if receipt.exists() or receipt.is_symlink():
            row = read(receipt)
            require(all(row[k] == record[k] for k in ("state", "release_id", "profile_sha256")),
                    "firmware attempt already reserved")
            record = row
        require(not destination.exists() and not destination.is_symlink(), "immutable release already exists")
        record["state"] = "ASSEMBLING"
        _save_record(receipt, record)
        try:
            with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".seal-") as scratch:
                root = Path(scratch) / "firmware"
                root.mkdir(mode=0o700)
                approved = _assemble(root, build_id, deployment, firmware, architecture, platform,
                                     profile_sha256, images, components, reuse or {}, reuse_roots or {},
                                     retain_from, retain_root, test_only, expected_layers, expected_auxiliary, expected_bases)
                root.rename(destination)
            origins = {str(Path(path).absolute()) for path in (reuse or {}).values()}
            if retain_from is not None:
                origins.add(str(Path(retain_from).absolute()))
            record.update(state="SEALED", manifest_sha256=approved, input_packages=sorted(origins),
                          scope="partial" if retain_from else "complete", image_keys=sorted(images.keys() | (reuse or {}).keys()))
            if retain_from:
                record["parent"] = dict(path=str(Path(retain_from).absolute()), manifest_sha256=retain_root)
            _save_record(receipt, record)
            return record
        except BaseException as exc:
            _save_record(receipt, {**record, "state": "FAILED"})
            if isinstance(exc, INPUT_ERRORS) and not isinstance(exc, DevtoolError):
                raise DevtoolError("invalid firmware assembly inputs") from exc
            raise
    finally:
        os.close(fd)


def candidate(output, *, profile_sha256, build_id=None, verification=None):
    """Select one recorded attempt. Never fall back after a failed or incomplete build."""
    base = Path(output).absolute()
    state = base / "state" / "firmware"
    try:
        if build_id is not None:
            path = state / key(build_id) / "attempt.json"
            row = read(path)
            require(row["release_id"] == build_id, "candidate identity differs")
        else:
            rows = []
            for path in state.glob("*/attempt.json"):
                item = read(path)
                if item["profile_sha256"] == profile_sha256:
                    require(key(item["release_id"]) == path.parent.name, "recorded candidate identity differs")
                    rows.append(item)
            require(rows, "no candidate for this project")
            row = max(rows, key=lambda r: r["started_at_ns"])
            for path in (base / "state/targets").glob("*/batch.json"):
                batch = read(path)
                if batch["profile_sha256"] == profile_sha256:
                    require(batch["started_at_ns"] <= row["started_at_ns"],
                            "newer component build has not sealed firmware")
        require(row["state"] == "SEALED", "selected firmware is not sealed")
        doc = verify(base / "image" / key(row["release_id"]), expected_root=row["manifest_sha256"],
                     verification=verification)
        require(doc["release_id"] == row["release_id"] and not doc["fixture"], "invalid release candidate")
        if build_id is None:
            require(doc["build"]["profile_sha256"] == sha(profile_sha256), "firmware profile differs")
            require(doc["build"]["engine"] == _engine()["engine"], "firmware producer differs")
        return row
    except DevtoolError:
        raise
    except INPUT_ERRORS as exc:
        raise DevtoolError("no valid candidate for this project") from exc
