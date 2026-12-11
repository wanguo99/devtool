"""Generic, explicitly trusted portable firmware adapter dispatch.

This module owns only selection and verified loading of a portable Python
adapter. All package semantics, target preflight, transfer and lifecycle
operations belong to the adapter. No TOML or original source is required.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

from ..model import DevtoolError
from ..runtime import external_environment
from ..runtime.ssh_session import HOST_ENV, SOCKET_ENV, password_session, session_options

HASH = re.compile(r"[0-9a-f]{64}\Z")
OPERATIONS = frozenset({
    "deploy", "update", "start", "stop", "status", "logs", "rollback",
    "recover", "clean", "clean-images", "clean-cache", "cancel-transfer", "restore-retired",
    "adapter-upgrade", "adapter-rollback", "adapter-recover",
})
MIGRATIONS = frozenset({"adapter-upgrade", "adapter-rollback", "adapter-recover"})
LIMIT = 16 * 1024 * 1024


def explicit(action, argv):
    """Only route explicit adapter selection, never ordinary configured tasks."""
    return action in OPERATIONS and any(
        word.split("=",1)[0] in ("--adapter-sha256","--adapter") for word in argv
    )


def regular(path):
    path = Path(path).absolute()
    if path.resolve() != path or not path.is_file() or not stat.S_ISREG(path.stat().st_mode):
        raise DevtoolError("Expected a canonical regular adapter/metadata file")
    return path


def file_bytes(path):
    path = regular(path)
    if path.stat().st_size > LIMIT:
        raise DevtoolError("Portable adapter or metadata exceeds size limit")
    data = path.read_bytes()
    if len(data) > LIMIT:
        raise DevtoolError("Portable adapter or metadata exceeds size limit")
    return data


def unique_pairs(items):
    result = {}
    for key,value in items:
        if key in result:
            raise DevtoolError("Duplicate firmware metadata key")
        result[key]=value
    return result


def declared_adapter(image, sha):
    directory = Path(image).absolute()
    if not directory.is_dir() or directory.resolve()!=directory:
        raise DevtoolError("Expected a canonical firmware directory")
    manifest = json.loads(file_bytes(directory/"manifest.json"),object_pairs_hook=unique_pairs)
    row = manifest["adapter"]
    if row["sha256"]!=sha:
        raise DevtoolError("Firmware adapter differs from independent SHA-256 approval")
    name = row["path"]
    if not isinstance(name,str) or any(x in ("",".","..") for x in name.split("/")) or "\\" in name or "\0" in name:
        raise DevtoolError("Invalid firmware adapter relative path")
    path = regular(directory/name)
    if not path.is_relative_to(directory):
        raise DevtoolError("Firmware adapter path escapes package")
    return path


def cache_root():
    return Path(os.environ.get("XDG_CACHE_HOME",str(Path.home()/".cache")))/"devtool"/"firmware-adapters"


def private_directory(path):
    path = Path(path).absolute()
    if path.resolve()!=path:
        raise DevtoolError("Noncanonical adapter cache directory")
    path.mkdir(mode=0o700,parents=True,exist_ok=True)
    info=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
        raise DevtoolError("Adapter cache must be private and owned by this user")
    return path


def verified(path, sha):
    data=file_bytes(path)
    if hashlib.sha256(data).hexdigest()!=sha:
        raise DevtoolError("Portable adapter SHA-256 differs from independent approval")
    return data


def cache_adapter(path, sha, *, root=None):
    data=verified(path,sha)
    root=private_directory(root or cache_root())
    final=root/sha
    if final.exists() or final.is_symlink():
        verified(final,sha)
        return final
    fd, temporary=tempfile.mkstemp(prefix=".adapter-",dir=root)
    tmp=Path(temporary)
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # Another client may store the identical digest concurrently.
        try:
            os.link(tmp,final)
        except FileExistsError:
            pass
        verified(final,sha)
        return final
    finally:
        tmp.unlink(missing_ok=True)


def dispatch(operation, argv, *, root=None, password_host=None, password=None):
    if operation not in OPERATIONS:
        raise DevtoolError("Unsupported firmware operation")
    options=argparse.ArgumentParser(add_help=False,allow_abbrev=False)
    options.add_argument("--adapter-sha256",required=True)
    options.add_argument("--adapter",type=Path)
    options.add_argument("--image",type=Path)
    options.add_argument("--peer-adapter",type=Path)
    options.add_argument("--peer-adapter-sha256")
    options.add_argument("--plan-only",action="store_true")
    options.add_argument("--dry-run",action="store_true")
    a, forwards=options.parse_known_args(argv)
    sha=a.adapter_sha256
    if not HASH.fullmatch(sha):
        raise DevtoolError("Supply an independently approved lowercase SHA-256")
    if operation in ("deploy","update") and a.image is None:
        raise DevtoolError("Firmware deploy/update requires --image")
    if operation not in ("deploy","update") and a.image is not None:
        raise DevtoolError("Lifecycle uses cached adapter and target state, not a local image")
    if a.adapter is not None:
        path=regular(a.adapter)
        # A review tool may inspect non-runnable fixtures in plan-only mode.
        if a.image and not a.plan_only:
            declared_adapter(a.image,sha)
    elif a.image:
        path=declared_adapter(a.image,sha)
    else:
        path=regular(Path(root or cache_root())/sha)
    verified(path,sha)
    peer=None
    if operation in MIGRATIONS:
        if not a.peer_adapter_sha256 or not HASH.fullmatch(a.peer_adapter_sha256) or a.peer_adapter_sha256==sha:
            raise DevtoolError("Supply a distinct independently approved peer adapter SHA-256")
        if a.plan_only:
            raise DevtoolError("Adapter migration preview requires target state; use --dry-run")
        peer=regular(a.peer_adapter or Path(root or cache_root())/a.peer_adapter_sha256)
        verified(peer,a.peer_adapter_sha256)
    elif a.peer_adapter or a.peer_adapter_sha256:
        raise DevtoolError("Peer adapter is only valid for explicit migration")
    # Migration preview is read-only locally as well as on target.
    mutation=operation not in MIGRATIONS or "--apply" in forwards
    if mutation and not (a.plan_only or a.dry_run):
        path=cache_adapter(path,sha,root=root)
    arguments=[*forwards,"--adapter-sha256",sha]
    if peer is not None:
        if mutation and not a.dry_run:
            peer=cache_adapter(peer,a.peer_adapter_sha256,root=root)
        arguments.extend(("--peer-adapter",str(peer),"--peer-adapter-sha256",a.peer_adapter_sha256))
    if a.image:arguments.extend(("--image",str(a.image.absolute())))
    if a.plan_only:arguments.append("--plan-only")
    if a.dry_run:arguments.append("--dry-run")
    # sys.executable is the frozen engine in binary installs, not Python.
    # Use the ordinary explicitly required Python interpreter.
    def launch():
        command = ["python3", str(path), "firmware", operation, *arguments]
        if not a.plan_only and (HOST_ENV in os.environ or SOCKET_ENV in os.environ):
            # The adapter must explicitly accept the protocol, so a frozen
            # legacy adapter cannot silently fall back to another connection.
            hosts = [word.split("=", 1)[1] if word.startswith("--host=") else
                     forwards[i + 1] if i + 1 < len(forwards) else ""
                     for i, word in enumerate(forwards) if word == "--host" or word.startswith("--host=")]
            if len(hosts) != 1 or not session_options(hosts[0]):
                raise DevtoolError("SSH password session requires its exact adapter destination")
            command.extend(("--ssh-auth", "password"))
        return subprocess.run(command, check=False, env=external_environment()).returncode
    if password_host and not a.plan_only:
        with password_session(password_host, password):
            return launch()
    return launch()


def main(operation, argv, *, password_host=None, password=None):
    try:
        return dispatch(operation,argv,password_host=password_host,password=password)
    except KeyboardInterrupt:
        print("devtool: interrupted", file=sys.stderr)
        return 130
    except (DevtoolError,OSError,ValueError,KeyError,TypeError) as exc:
        print("devtool:",exc,file=sys.stderr)
        return 2
