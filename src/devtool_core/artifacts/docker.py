"""Offline Docker export with immutable tags and verified reuse."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

from ..runtime import external_environment
from ..runtime.output import physical
from ..model import DevtoolError


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def docker(*args):
    try:
        return subprocess.check_output(["docker", "image", *args], env=external_environment())
    except subprocess.CalledProcessError as exc:
        raise DevtoolError(f"Docker {args[0]} failed") from exc


def matches(tar, iid, config):
    # Classic Docker uses a config digest. The containerd store exposes
    # the manifest (or image index) digest as the image ID instead.
    if iid == config:
        return True
    index = json.load(tar.extractfile("index.json"))
    if not any(item["digest"] == iid for item in index["manifests"]):
        return False

    def points_to_config(key, depth):
        if depth > 2 or not re.fullmatch("sha256:[0-9a-f]{64}", key):
            return False
        try:
            raw = tar.extractfile("blobs/sha256/" + key[7:]).read()
        except KeyError:
            return False
        if "sha256:" + hashlib.sha256(raw).hexdigest() != key:
            return False
        data = json.loads(raw)
        if "config" in data:
            return data["config"]["digest"] == config
        return any(points_to_config(child["digest"], depth + 1) for child in data["manifests"])

    return points_to_config(iid, 0)


def verify(path, info):
    if path.is_symlink() or not path.is_file() or digest(path) != info["sha256"]:
        raise DevtoolError(f"invalid archive digest: {path}")
    try:
        with tarfile.open(path) as tar:
            entries = json.load(tar.extractfile("manifest.json"))
            if len(entries) != 1 or info["tag"] not in (entries[0]["RepoTags"] or []):
                raise ValueError("unexpected archive tag")
            raw = tar.extractfile(entries[0]["Config"]).read()
            cfg = json.loads(raw)
            if (not matches(tar, info["image_id"], "sha256:" + hashlib.sha256(raw).hexdigest()) or
                    cfg["os"] + "/" + cfg["architecture"] != info["platform"]):
                raise ValueError("invalid image identity or platform")
    except (KeyError, TypeError, ValueError, tarfile.TarError) as exc:
        raise DevtoolError(f"invalid Docker archive {path}: {exc}") from exc


def export(args):
    path = Path(args.output).absolute()
    physical(path.parent).mkdir(parents=True, exist_ok=True)
    meta = path.with_suffix(".json")
    if path.suffix != ".tar" or path.is_symlink() or meta.is_symlink():
        raise DevtoolError("expected a regular .tar destination")
    if args.image.startswith("-") or (args.repository and args.repository.startswith("-")):
        raise DevtoolError("invalid image reference")
    image = json.loads(docker("inspect", args.image))[0]
    iid = image["Id"]
    platform = image["Os"] + "/" + image["Architecture"]
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", iid) or platform != args.platform:
        raise DevtoolError(f"unexpected image ID or platform: {iid} {platform}")
    repo = args.repository or path.stem
    tag = f"{repo}:{iid[7:]}"
    info = dict(image_id=iid, platform=platform, tag=tag, source=args.image)
    if meta.is_file() and path.is_file():
        try:
            old = json.loads(meta.read_bytes())
            if all(old.get(k) == v for k, v in info.items()):
                verify(path, old)
                print(f"reuse {path.name}")
                return 0
        except (ValueError, AttributeError, KeyError, DevtoolError):
            pass
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        archive = Path(tmp) / path.name
        docker("tag", iid, tag)
        docker("save", "-o", str(archive), tag)
        info["sha256"] = digest(archive)
        verify(archive, info)
        record = archive.with_suffix(".json")
        record.write_text(json.dumps(info, sort_keys=True) + "\n")
        archive.replace(path)
        record.replace(meta)
    print(f"export {path.name} {iid}")
    return 0


def verify_selection(root, plan):
    """Validate selected exports before any remote changes."""
    def metadata(path):
        physical(path)
        try:
            value = json.loads(path.read_bytes())
            if not isinstance(value, dict):
                raise ValueError
            return value
        except ValueError as exc:
            raise DevtoolError(f"invalid metadata: {path}") from exc

    identities = {}
    for key in {service["image"] for service in plan.services.values()}:
        path = physical(root / "docker" / f"{key}.tar")
        info = metadata(path.with_suffix(".json"))
        repo = plan.settings.get("image_prefix", "") + key
        if (info.get("project", root.parent.name) != root.parent.name
                or info.get("platform") != "linux/" + plan.device["architecture"]
                or not re.fullmatch("sha256:[0-9a-f]{64}", str(info.get("image_id")))
                or info.get("tag") != repo + ":" + info["image_id"][7:] or not info.get("sha256")):
            raise DevtoolError(f"incompatible export: {path}")
        verify(path, info)
        identities[key] = info["image_id"]
    for task in plan.file_tasks.values():
        for source, _ in task["files"]:
            path = physical(root / source)
            if path.name.endswith(".tar.gz"):
                record = metadata(path.with_name(path.name[:-7] + ".json"))
                if record.get("project", root.parent.name) != root.parent.name or digest(path) != record.get("sha256"):
                    raise DevtoolError(f"invalid package: {path}")
    return identities
