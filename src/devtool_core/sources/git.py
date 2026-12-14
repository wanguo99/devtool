"""Prepare direct gitlinks and protect local work before update or removal."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from ..model import DevtoolError
from ..runtime import external_environment
from ..runtime.output import physical


def git(path, *args):
    env = external_environment()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(key, None)
    argv = ["git", "-c", "submodule.recurse=false", "-c", "fetch.recurseSubmodules=false", *args]
    result = subprocess.run(argv, cwd=path, env=env, capture_output=True, text=True)
    if result.returncode:
        raise DevtoolError(f"{path}: git {args[0]} failed ({result.returncode})")
    return result.stdout.rstrip("\n")


def verify_root(path):
    if not path.is_dir() or git(path, "rev-parse", "--show-toplevel") != str(path):
        raise DevtoolError(f"not a checkout root: {path}")


def links(path):
    for entry in git(path, "ls-files", "--stage", "-z").split("\0"):
        if entry.startswith("160000 "):
            fields, relative = entry.split("\t", 1)
            if fields.split()[2] != "0":
                raise DevtoolError(f"unmerged submodule: {path / relative}")
            yield physical(path / relative), fields.split()[1]


def missing(child):
    return not child.exists() or (child.is_dir() and not any(child.iterdir()))


def prepare(path, update=False):
    for child, expected in links(path):
        if missing(child) or update:
            git(path, "submodule", "update", "--init", "--checkout", "--", str(child.relative_to(path)))
        verify_root(child)
        if (git(child, "rev-parse", "HEAD") != expected or
                git(child, "status", "--porcelain", "--ignore-submodules=none")):
            print(f"preserving local submodule: {child}", file=sys.stderr)


def protect(path, removing=False):
    verify_root(path)
    modules = set()
    for child, expected in links(path):
        if missing(child):
            continue
        verify_root(child)
        if git(child, "rev-parse", "HEAD") != expected:
            raise DevtoolError(f"submodule checkout changed: {child}")
        protect(child, removing)
        modules.add(Path(git(child, "rev-parse", "--absolute-git-dir")).resolve())
    flags = ["--ignored"] if removing else []
    if git(path, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none", *flags):
        raise DevtoolError(f"local changes at {path}")
    if git(path, "rev-list", "-1", "HEAD", "--branches", "--not", "--remotes=origin"):
        raise DevtoolError(f"unpublished work at {path}")
    if removing:
        gitdir = Path(git(path, "rev-parse", "--absolute-git-dir"))
        if git(path, "stash", "list") or (gitdir / "worktrees").exists():
            raise DevtoolError(f"stash or linked worktree at {path}")
        for head in (gitdir / "modules").rglob("HEAD"):
            if (head.parent / "objects").is_dir() and head.parent.resolve() not in modules:
                raise DevtoolError(f"unverified submodule data at {head.parent}")


def repository(path, source, action):
    physical(path)
    if not path.exists() and action == "download":
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            checkout = Path(temp) / "checkout"
            git(path.parent, "clone", "--no-recurse-submodules", "--branch", source.branch,
                "--", source.url, str(checkout))
            if source.submodules:
                prepare(checkout)
            if path.exists() or path.is_symlink():
                raise DevtoolError(f"destination appeared: {path}")
            checkout.rename(path)
        return
    verify_root(path)
    if git(path, "config", "--get", "remote.origin.url") != source.url:
        raise DevtoolError(f"origin mismatch: {path}")
    if git(path, "branch", "--show-current") != source.branch:
        if action != "download":
            raise DevtoolError(f"unexpected branch: {path}")
        print(f"preserving current branch: {path}", file=sys.stderr)
    if action == "download":
        if git(path, "status", "--porcelain"):
            print(f"preserving local changes: {path}", file=sys.stderr)
        if source.submodules:
            prepare(path)
        return
    if action == "remove":
        if not (path / ".git").is_dir() or (path / ".git").is_symlink() or path.is_mount():
            raise DevtoolError(f"not an independent checkout: {path}")
        protect(path, removing=True)
        shutil.rmtree(path)
        return
    protect(path)
    branch = source.branch
    git(path, "fetch", "--no-tags", "origin", f"refs/heads/{branch}:refs/remotes/origin/{branch}")
    target = git(path, "rev-parse", "FETCH_HEAD")
    git(path, "merge-base", "--is-ancestor", "HEAD", target)
    git(path, "merge", "--ff-only", "--no-overwrite-ignore", target)
    if source.submodules:
        prepare(path, update=True)
