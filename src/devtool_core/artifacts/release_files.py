"""Strict file and metadata boundaries shared by portable firmware and OCI."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import stat

from ..model import DevtoolError
from .archive import MAX_MEMBERS, MAX_METADATA, member_name
from .identity import HEX, digest_file


def require(valid, reason):
    if not valid:
        raise DevtoolError(reason)


def key(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", value),
            "invalid release member name")
    return value


def sha(value):
    require(isinstance(value, str) and HEX.fullmatch(value), "invalid release digest")
    return value


def canonical_digest(doc):
    data = json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(data).hexdigest()


def _unique(values):
    doc = {}
    for name, value in values:
        require(name not in doc, "duplicate JSON key in release")
        doc[name] = value
    return doc


def read(path: Path, expected=None):
    require(path.resolve() == path and path.is_file() and path.stat().st_size <= MAX_METADATA,
            "invalid release metadata file")
    raw = path.read_bytes()
    if expected is not None:
        require(hashlib.sha256(raw).hexdigest() == sha(expected), "release metadata digest differs")
    return json.loads(raw, object_pairs_hook=_unique,
                      parse_constant=lambda _: require(False, "non-finite JSON value"))


def write(path: Path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, sort_keys=True, indent=2, allow_nan=False) + "\n")


def reference(root, name):
    return {"path": name, "sha256": digest_file(root / name)}


def referenced(root, inventory, ref, name):
    require(name in inventory and ref == {"path": name, "sha256": inventory[name]},
            "unbound or missing release member")
    return read(root / name, inventory[name])


def _stamp(path):
    info = path.lstat()
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def file_set(root):
    """Capture directory membership and object identity without reading payloads."""
    require(root.is_dir() and root.resolve() == root, "expected a canonical firmware directory")
    result = {".": _stamp(root)}
    for i, path in enumerate(root.rglob("*")):
        require(i < MAX_MEMBERS, "firmware member limit exceeded")
        name = member_name(path.relative_to(root).as_posix())
        require(not any(ord(ch) < 32 for ch in name), "invalid firmware path")
        info = result[name] = _stamp(path)
        mode = info[2]
        require(stat.S_ISDIR(mode) or stat.S_ISREG(mode) and not mode & (stat.S_ISUID | stat.S_ISGID),
                "unsafe firmware member")
    return result


def inventory(root):
    result, inodes = {}, {}
    for name, info in file_set(root).items():
        if stat.S_ISREG(info[2]) and name != "SHA256SUMS":
            if info not in inodes:
                inodes[info] = digest_file(root / name)
            result[name] = inodes[info]
    return result


def finish(root, doc):
    files = inventory(root)
    require("manifest.json" not in files, "firmware already sealed")
    doc["content_sha256"] = canonical_digest(files)
    write(root / "manifest.json", doc)
    files["manifest.json"] = digest_file(root / "manifest.json")
    (root / "SHA256SUMS").write_text("".join(f"{files[name]}  {name}\n" for name in sorted(files)))
    return files["manifest.json"]


def checked_inventory(root, doc, approved):
    files = inventory(root)
    path = root / "SHA256SUMS"
    require(path.is_file() and path.stat().st_size <= MAX_METADATA, "invalid package checksums")
    listed = {}
    for line in path.read_text().splitlines():
        digest, sep, name = line.partition("  ")
        require(sep and name not in listed, "invalid or duplicate package checksum")
        listed[name] = sha(digest)
    require(files == listed and files.pop("manifest.json", None) == approved, "package checksum differs")
    require(canonical_digest(files) == doc["content_sha256"], "firmware contents differ from manifest")
    return files
