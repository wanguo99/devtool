"""Explicit managed Compose delivery over one authenticated SSH endpoint."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import tarfile
import uuid
import zlib

from ..model import DevtoolError, Target
from ..runtime import external_environment
from ..runtime.targets import absolute_remote, ssh_base
from .managed_target import private_hashes, valid_cache_root
from .oci_layout import read_json, verify_docker_manifest
from .rsync import rsync_options


# Source bytes are included as package data in the single-file executable.
# Only the digest and size go on the command line. SSH carries private inputs.
_BOOTSTRAP = """import hashlib,sys
code=sys.stdin.buffer.read(int(sys.argv[1]))
if hashlib.sha256(code).hexdigest()!=sys.argv[2]:
    sys.exit(2)
exec(compile(code,'<managed>','exec'))
"""


def _call(target, request):
    code = Path(__file__).with_name("managed_target.py").read_bytes()
    argv = ["python3", "-I", "-B", "-c", _BOOTSTRAP, str(len(code)), hashlib.sha256(code).hexdigest()]
    command = [*ssh_base(target), "--", target.host, shlex.join(argv)]
    result = subprocess.run(command, input=code + json.dumps(request).encode(),
                            capture_output=True, env=external_environment())
    key = request.get("request_id")
    hint = " for request " + key if key and re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", key) else ""
    if result.returncode:
        raise DevtoolError("Managed target result unknown" + hint + ". Check status before retrying or using recover")
    try:
        reply = json.loads(result.stdout)
        if reply.get("error"):
            advice = ""
            if request.get("phase") == "activate":
                advice = f". Check status{hint} before retrying or using recover"
            raise DevtoolError("Managed target rejected request: " + reply["error"] + advice)
        return reply["result"]
    except DevtoolError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise DevtoolError("Invalid target receipt" + hint + ". Check status before retrying or using recover") from exc


def _unpacked(layer):
    # Charge logical file blocks plus directory/metadata overhead for the
    # target store, independently of byte reuse in the transfer cache.
    allocated = 0
    try:
        with tarfile.open(layer, "r|*", bufsize=64 * 1024) as archive:
            for entry in archive:
                allocated += 4096 + ((entry.size + 4095) // 4096) * 4096
                if allocated > 1 << 40:
                    raise DevtoolError("Layer exceeds capacity limit")
                archive.members.clear()
    except (tarfile.TarError, EOFError, OSError, zlib.error) as exc:
        raise DevtoolError("Cannot measure OCI layer expansion") from exc
    return allocated


def _describe(identity, path):
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", identity):
        raise DevtoolError("Use complete config digests as image keys")
    if path.resolve() != path.absolute():
        raise DevtoolError("Noncanonical image payload")
    entries = {}
    for file in path.rglob("*"):
        if file.is_symlink() or not (file.is_dir() or file.is_file()):
            raise DevtoolError("Unsafe image payload")
        if file.is_file():
            name = file.relative_to(path).as_posix()
            with file.open("rb") as stream:
                sha = hashlib.file_digest(stream, "sha256").hexdigest()
            if name.startswith("blobs/") and name != "blobs/sha256/" + sha:
                raise DevtoolError("Corrupt image payload")
            entries[name] = [sha, file.stat().st_size]
    try:
        item, = read_json(path, "manifest.json")
        tag, = item["RepoTags"]
        index, = read_json(path, "index.json")["manifests"]
        if item["Config"] != "blobs/sha256/" + identity[7:]:
            raise DevtoolError("Image config mismatch")
        verify_docker_manifest(path, set(entries), tag, identity + " linux")
        return {"tag": tag, "index": index["digest"], "entries": entries,
                "allocation": sum(_unpacked(path / name) for name in item["Layers"])}
    except (KeyError, IndexError, ValueError, TypeError) as exc:
        raise DevtoolError("Invalid single-image OCI payload") from exc


def _verified_images(verification, images):
    """Use only the inventory authenticated during this delivery. Measure each layer once."""
    verification.assert_current()
    unique, layers, result = {}, {}, {}
    for identity, path in images.items():
        path = Path(path).absolute()
        row = verification.payload(path, identity)
        layers[identity] = []
        for name in row["layers"]:
            key = tuple(row["entries"][name])
            unique.setdefault(key, path / name)
            layers[identity].append(key)
        result[identity] = dict(tag=row["tag"], index=row["index"], entries=row["entries"])
    # Start large compressed layers first. Only the controller runs workers.
    ordered = sorted(unique, key=lambda key: key[1], reverse=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        allocations = dict(zip(ordered, pool.map(_unpacked, (unique[key] for key in ordered)), strict=True))
    for identity, keys in layers.items():
        result[identity]["allocation"] = sum(allocations[key] for key in keys)
    verification.assert_current()
    return result


def _send(target, images, missing, request_id):
    counts = []
    for key, names in missing.items():
        if key not in images or not names:
            raise DevtoolError("Invalid image selection")
        folder = target.workdir + "/incoming/" + request_id + "/" + key[7:]
        command = [*rsync_options(), "--from0", "--files-from=-", "-e", shlex.join(ssh_base(target)),
                   "--", str(Path(images[key]).absolute()) + "/", target.host + ":" + folder + "/"]
        proc = subprocess.run(command, input=b"\0".join(n.encode() for n in names) + b"\0",
                              capture_output=True, env={**external_environment(), "LC_ALL": "C"})
        if proc.returncode:
            raise DevtoolError(f"Managed transfer interrupted for request {request_id}. Inspect target status")
        summary = re.search(rb"sent ([0-9,]+) bytes\s+received ([0-9,]+) bytes", proc.stdout)
        if summary:
            counts.append(tuple(int(value.replace(b",", b"")) for value in summary.groups()))
    if len(counts) == len(missing):
        return {"sent": sum(r[0] for r in counts), "received": sum(r[1] for r in counts)}
    return None


def run(operation, *, host, root, project, spec=None, images=None, files=None, port=22,
        expected_revision=None, request_id=None, apply=False, plan_sha256=None,
        grants=(), service=None, tail=100, dry_run=False, cache_from=None, verification=None, partial=False, known_hosts=None):
    """Use only after verifying the release root and all project bindings."""
    target = Target("managed", "ssh", absolute_remote(str(root)), host=host, port=port,
                    known_hosts=known_hosts or "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project) or not re.fullmatch(r"/[a-zA-Z0-9_./-]+", target.workdir):
        raise DevtoolError("Invalid project name or remote directory")
    request = dict(operation=operation, root=target.workdir, project=project, expected_revision=expected_revision,
                   grants=list(grants), apply=apply, plan_sha256=plan_sha256, service=service, tail=tail,
                   dry_run=dry_run, request_id=request_id)
    if cache_from is not None:
        if operation != "deploy" or not valid_cache_root(str(cache_from)):
            raise DevtoolError("Invalid deployment cache source")
        request["cache_from"] = str(cache_from)
    if operation not in ("deploy", "update"):
        if partial or any(v is not None for v in (spec, images, files)):
            raise DevtoolError("Existing instances use their recorded configuration")
        if expected_revision is None and operation in ("start", "stop", "rollback"):
            status = _call(target, {**request, "operation": "status"})
            request["expected_revision"] = status["revision"]
        return _call(target, request)
    if apply or plan_sha256 or not spec or partial and operation != "update":
        raise DevtoolError("Delivery requires an approved deployment specification")
    images = images or {}
    key = request_id or uuid.uuid4().hex
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", key):
        raise DevtoolError("Unsafe request ID")
    private = dict(files or {})
    request.update(request_id=key, spec=spec, partial=partial, private_sha256=private_hashes(private))
    # Bind the reservation to the revision observed before measuring layers.
    # Only a dry run needs a separate read-only probe.
    checked = _call(target, {**request, "phase": "check"})
    if checked.get("request_id") != key or not checked.get("revision"):
        raise DevtoolError("Invalid target revision receipt")
    archives = (_verified_images(verification, images) if verification is not None else
                {k: _describe(k, Path(path)) for k, path in images.items()})
    request.update(phase="probe" if dry_run else "prepare", images=archives, expected_revision=checked["revision"])
    prepared = _call(target, request)
    if dry_run or prepared.get("replayed"):
        return prepared
    if prepared["revision"] != checked["revision"] or prepared["request_id"] != key:
        raise DevtoolError("Transfer reservation changed")
    if prepared.get("unchanged"):
        return prepared
    for image, entries in prepared["missing"].items():
        if image not in images or not set(entries) <= request["images"][image]["entries"].keys():
            raise DevtoolError("Unexpected requested image members")
    if verification is not None:
        verification.assert_current()
    counters = _send(target, images, prepared["missing"], key)
    if verification is not None:
        verification.assert_current()
    request.update(phase="activate", files={name: base64.b64encode(value).decode() for name, value in private.items()})
    receipt = _call(target, request)
    return {**receipt, "rsync_bytes": counters}
