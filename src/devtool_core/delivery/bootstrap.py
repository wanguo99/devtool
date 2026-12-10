"""Install only explicitly declared project files and remote prerequisites."""
from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile

from ..model import DevtoolError, Target
from ..profile import CONFIG, encode_document, read_profile
from ..runtime import run_checked
from ..runtime.docker import DIGEST_IMAGE, pull_image_ref
from ..runtime.naming import OWNER_PATH, project_origin, workspace_origin
from ..runtime.remote_workspace import prepare
from ..runtime.targets import absolute_remote, remote

LIMIT = 32 * 1024 * 1024  # management files, not application build payloads
WIRE_LIMIT = 48 * 1024 * 1024
HEX = re.compile(r"[0-9a-f]{64}\Z")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_path(name):
    if not isinstance(name, str) or any(c in name for c in "\0\r\n"):
        raise DevtoolError("invalid preparation file name")
    path = PurePosixPath(name)
    if (path.is_absolute() or not path.parts or ".." in path.parts or ".git" in path.parts or
            path.parts[0] in ("devtool", ".devtool-bootstrap")):
        raise DevtoolError("preparation file must be a project-relative non-engine file: " + name)
    return path.as_posix()


def safe_file(root, name):
    current = root
    for part in PurePosixPath(file_path(name)).parts:
        current = current / part
        if current.is_symlink():
            raise DevtoolError("symlink in managed preparation path: " + str(current))
    return current


def validate_dependencies(tools, images):
    if not isinstance(tools, (tuple, list)) or not isinstance(images, (tuple, list)):
        raise DevtoolError("invalid preparation dependency lists")
    for tool in tools:
        if not isinstance(tool, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]*", tool):
            raise DevtoolError("invalid remote tool dependency")
    seen = {}
    for item in images:
        if not isinstance(item, dict) or set(item) != {"image", "platform"}:
            raise DevtoolError("image dependency requires image and platform")
        pull_image_ref(item["image"])
        if not isinstance(item["platform"], str) or item["platform"] not in ("linux/amd64", "linux/arm64"):
            raise DevtoolError("image dependency platform must be linux/amd64 or linux/arm64")
        if item["image"] in seen and seen[item["image"]] != item["platform"]:
            raise DevtoolError("conflicting platforms for remote dependency: " + item["image"])
        seen[item["image"]] = item["platform"]


def bundle(root: Path, config: Path, files):
    config = config.resolve()
    profile = read_profile(config, root=root)
    selected = {CONFIG: config}
    snapshots = {CONFIG: encode_document(profile.document) if len(profile.sources) > 1 else profile.sources[config]}
    for path, data in profile.sources.items():
        if path.is_relative_to(root) and path != root / CONFIG:
            name = file_path(path.relative_to(root).as_posix())
            selected[name] = path
            snapshots[name] = snapshots[CONFIG] if path == config else data
    for name in files:
        name = file_path(name)
        source = safe_file(root, name)
        if name in selected and selected[name] != source:
            raise DevtoolError("preparation file conflicts with selected config: " + name)
        selected[name] = source
    records = []
    total = 0
    for name, path in sorted(selected.items()):
        if not path.is_file() or path.is_symlink():
            raise DevtoolError("preparation source must be an existing regular file: " + str(path))
        info = path.stat()
        if info.st_size > LIMIT:
            raise DevtoolError("preparation management files exceed size limit; use a staged artifact transfer")
        data = snapshots.get(name)
        current = path.read_bytes()
        if len(current) != info.st_size or path.stat().st_mtime_ns != info.st_mtime_ns:
            raise DevtoolError("preparation source changed while reading: " + str(path))
        if path in profile.sources and current != profile.sources[path]:
            raise DevtoolError("TOML configuration changed during preparation: " + str(path))
        if data is None:
            data = current
        total += len(data)
        if total > LIMIT:
            raise DevtoolError("preparation management files exceed size limit; use a staged artifact transfer")
        mode = 0o755 if info.st_mode & 0o111 else 0o644
        records.append({"path": name, "mode": mode, "sha256": digest(data),
                        "content": base64.b64encode(data).decode("ascii")})
    payload = json.dumps({"schema": 1, "files": records}, separators=(",", ":"), sort_keys=True).encode()
    if len(payload) > WIRE_LIMIT:
        raise DevtoolError("preparation bundle exceeds wire limit")
    return payload


def decode_bundle(data, expected):
    if len(data) > WIRE_LIMIT or not HEX.fullmatch(expected) or digest(data) != expected:
        raise DevtoolError("preparation bundle SHA-256 or size differs")
    doc = json.loads(data)
    if not isinstance(doc, dict) or doc.get("schema") != 1 or set(doc) != {"schema", "files"} or not isinstance(doc["files"], list):
        raise DevtoolError("invalid preparation bundle")
    files = {}
    total = 0
    for item in doc["files"]:
        if not isinstance(item, dict) or set(item) != {"path", "mode", "sha256", "content"}:
            raise DevtoolError("invalid preparation file entry")
        name = file_path(item["path"])
        if name in files or item["mode"] not in (0o644, 0o755):
            raise DevtoolError("duplicate preparation file or invalid mode: " + name)
        try:
            content = base64.b64decode(item["content"], validate=True)
        except (TypeError, ValueError) as exc:
            raise DevtoolError("invalid preparation file content") from exc
        total += len(content)
        if total > LIMIT or digest(content) != item["sha256"]:
            raise DevtoolError("preparation file SHA-256 or size differs: " + name)
        files[name] = (content, item["mode"], item["sha256"])
    if CONFIG not in files:
        raise DevtoolError("preparation bundle lacks selected configuration")
    # A file cannot also be the parent of another file.
    for name in files:
        if any(parent.as_posix() in files for parent in PurePosixPath(name).parents):
            raise DevtoolError("overlapping preparation file paths")
    return files


def write_atomic(path, content, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".devtool-file-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def file_identity(path):
    if not path.is_file() or path.is_symlink():
        raise DevtoolError("managed preparation path is not a regular file: " + str(path))
    with path.open("rb") as stream:
        return {"sha256": hashlib.file_digest(stream, "sha256").hexdigest(), "mode": stat.S_IMODE(path.stat().st_mode)}


def install_files(root, files, workspace_id):
    if root.is_symlink() or not root.is_dir() or (root / ".git").exists() or (root / ".git").is_symlink():
        raise DevtoolError("preparation requires an ordinary non-Git managed workspace")
    info = root.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise DevtoolError("unsafe remote preparation workspace permissions")
    if project_origin(root).workspace_id != workspace_id or not workspace_id:
        raise DevtoolError("preparation workspace identity differs")
    state = root / OWNER_PATH.parent
    lock = state / "files.lock"
    manifest = state / "files.json"
    if lock.is_symlink() or manifest.is_symlink() or (lock.exists() and not lock.is_file()) or (manifest.exists() and not manifest.is_file()):
        raise DevtoolError("invalid preparation state path")
    with lock.open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        previous = json.loads(manifest.read_text()) if manifest.exists() else {}
        if not isinstance(previous, dict) or any(not isinstance(v, dict) or set(v) != {"sha256", "mode"}
                or not isinstance(v["sha256"], str) or not HEX.fullmatch(v["sha256"]) or v["mode"] not in (0o644, 0o755)
                for v in previous.values()):
            raise DevtoolError("invalid managed preparation file manifest")
        # Validate every destination before updating any existing file.
        current = {}
        for name, (_, mode, sha) in files.items():
            dest = safe_file(root, name)
            for parent in dest.parents:
                if parent == root:
                    break
                if parent.exists() and not parent.is_dir():
                    raise DevtoolError("preparation parent is not a directory: " + str(parent))
            actual = file_identity(dest) if dest.exists() else None
            desired = {"mode": mode, "sha256": sha}
            if actual is not None and actual != previous.get(name) and (name in previous or actual != desired):
                raise DevtoolError("refusing to overwrite modified or unmanaged preparation file: " + str(dest))
            current[name] = actual
        changed = 0
        for name, (content, mode, sha) in files.items():
            dest = safe_file(root, name)
            actual = file_identity(dest) if dest.exists() else None
            if actual != current[name]:
                raise DevtoolError("preparation file changed during installation: " + str(dest))
            desired = {"mode": mode, "sha256": sha}
            if actual != desired:
                write_atomic(dest, content, mode)
                previous[name] = desired
                write_atomic(manifest, (json.dumps(previous, sort_keys=True) + "\n").encode(), 0o600)
                changed += 1
            # Identical unmanaged files are reused without claiming ownership.
        return changed


def inspect_dependency(image):
    try:
        result = run_checked(["docker", "image", "inspect", image], capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        if any(token in (exc.stderr or "").lower() for token in ("no such image", "no such object")):
            return None
        raise
    info = json.loads(result.stdout)
    if not isinstance(info, list) or len(info) != 1 or not isinstance(info[0], dict):
        raise DevtoolError("invalid Docker dependency inspection result")
    return info[0]


def prepare_dependencies(tools, images):
    validate_dependencies(tools, images)
    for tool in dict.fromkeys([*tools, *(["docker"] if images else [])]):
        if not shutil.which(tool):
            raise DevtoolError("missing target tool: " + tool)
    pulled = []
    for item in images:
        image, platform = item["image"], item["platform"]
        info = inspect_dependency(image)
        if info is None:
            run_checked(["docker", "pull", "--platform", platform, image])
            info = inspect_dependency(image)
            pulled.append(image)
        if not info or (info.get("Os", "") + "/" + info.get("Architecture", "")) != platform:
            raise DevtoolError("remote dependency architecture mismatch: " + image)
        if DIGEST_IMAGE.fullmatch(image) and info.get("Id") != image.split("@", 1)[1] and image not in (info.get("RepoDigests") or []):
            raise DevtoolError("remote dependency digest mismatch: " + image)
    return pulled


def receive(root, data, expected, workspace_id, tools, images):
    validate_dependencies(tools, images)
    files = decode_bundle(data, expected)
    # Check executable prerequisites before updating the tracked management files.
    for tool in dict.fromkeys([*tools, *(["docker"] if images else [])]):
        if not shutil.which(tool):
            raise DevtoolError("missing target tool: " + tool)
    changed = install_files(root, files, workspace_id)
    pulled = prepare_dependencies(tools, images)
    return {"files_updated": changed, "images_pulled": pulled}


def prepare_remote(root, config, target: Target, distribution, files, tools, images):
    validate_dependencies(tools, images)
    data = bundle(root, config, files)
    owner = workspace_origin(root, target, project_origin(root))
    if target.shared_root:
        if target.userdir != str(PurePosixPath(target.workdir).parent) or target.shared_root != str(PurePosixPath(target.userdir).parent):
            raise DevtoolError("inconsistent derived remote workdir")
        absolute_remote(target.shared_root)
    result = prepare(root, target, target.shared_root, target.userdir, distribution, owner, reject_git=True)
    remote(target, ["./devtool", "_internal", "transport", "receive-prepare", "--root", target.workdir,
                    "--sha256", digest(data), "--workspace-id", owner.workspace_id,
                    "--dependencies", json.dumps({"tools": tools, "images": images}, separators=(",", ":"))], input=data)
    return {**result, "workdir": target.workdir, "workspace_id": owner.workspace_id}
