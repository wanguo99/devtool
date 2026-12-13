"""Freeze the checkout bytes selected by Git, including unstaged changes."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess

from .identity import digest_file
from ..model import DevtoolError
from ..runtime import external_environment


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def git(repo, *argv, raw=False):
    out = subprocess.check_output(["git", "-C", str(repo), *argv], env=external_environment())
    return out if raw else out.decode().strip()


def files(root):
    listed = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", raw=True)
    for name in sorted(set(listed.split(b"\0")) - {b""}):
        path = root / os.fsdecode(name)
        if path.parent.resolve() != path.parent or not path.is_relative_to(root):
            raise DevtoolError("unsafe source path")
        if path.is_symlink() or path.is_file():
            yield path
        elif path.is_dir() and (path / ".git").exists():
            yield from files(path)
        elif path.exists() and not path.is_dir():
            raise DevtoolError("special file in component input")


def inventory(root, paths=None):
    if not root.is_dir() or root.resolve() != root:
        raise DevtoolError(f"unsafe or absent directory: {root}")
    entries = {}
    for path in paths if paths is not None else root.rglob("*"):
        name = path.relative_to(root).as_posix()
        info = path.lstat()
        if path.is_symlink():
            link = path.readlink()
            if link.is_absolute() or not path.resolve().is_relative_to(root):
                raise DevtoolError(f"unsafe link: {name}")
            entries[name] = dict(type="link", target=str(link))
        elif path.is_dir():
            entries[name] = dict(type="directory")
        elif stat.S_ISREG(info.st_mode):
            entries[name] = dict(type="file", size=info.st_size, mode=stat.S_IMODE(info.st_mode),
                                 sha256=digest_file(path))
        else:
            raise DevtoolError(f"special file: {name}")
    return entries


def source_inventory(repo):
    # Git stores the owner execute bit, not checkout-specific umask permissions.
    entries = inventory(repo, files(repo))
    for row in entries.values():
        if row["type"] == "file":
            row["mode"] = 0o755 if row["mode"] & stat.S_IXUSR else 0o644
    return entries


def observe(root, key, spec, destination=None):
    repo = root / spec["path"]
    if (repo.resolve() != repo or not repo.is_relative_to(root) or not (repo / ".git").exists()
            or git(repo, "rev-parse", "--show-toplevel") != str(repo)
            or git(repo, "remote", "get-url", "origin") != spec["url"]):
        raise DevtoolError(f"missing or incorrect checkout for {key}")
    branch, head = git(repo, "branch", "--show-current"), git(repo, "rev-parse", "HEAD")
    if spec.get("revision"):
        if head != git(repo, "rev-parse", "--verify", spec["revision"] + "^{commit}"):
            raise DevtoolError(f"revision differs: {key}")
    elif spec.get("branch") and branch != spec["branch"]:
        raise DevtoolError(f"branch differs: {key}")
    entries = source_inventory(repo)
    links = {}
    for row in git(repo, "ls-files", "--stage", "-z", raw=True).split(b"\0"):
        if row.startswith(b"160000 "):
            meta, name = os.fsdecode(row).split("\t", 1)
            sub = repo / name
            links[name] = dict(declared=meta.split()[1],
                               actual=git(sub, "rev-parse", "HEAD") if (sub / ".git").exists() else None)
    if destination:
        destination.mkdir(parents=True)
        for name in entries:
            copied = destination / name
            copied.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(repo / name, copied, follow_symlinks=False)
            if entries[name]["type"] == "file":
                copied.chmod(entries[name]["mode"])
        if (inventory(destination, (destination / p for p in entries)) != entries
                or source_inventory(repo) != entries or git(repo, "rev-parse", "HEAD") != head):
            raise DevtoolError("component source changed during capture")
    return dict(task=key, url=spec["url"], head=head, declared_branch=spec.get("branch", ""),
                actual_branch=branch, gitlinks=links, dirty=bool(git(repo, "status", "--porcelain")),
                sha256=digest(entries))
