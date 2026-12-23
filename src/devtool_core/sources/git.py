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


def protect(path, removing=False, switching=False):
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
    if switching and git(path, "branch", "--show-current"):
        return  # Local commits remain reachable on the original branch.
    if git(path, "rev-list", "-1", "HEAD", "--branches", "--not", "--remotes=origin"):
        raise DevtoolError(f"unpublished work at {path}")
    if removing:
        gitdir = Path(git(path, "rev-parse", "--absolute-git-dir"))
        if git(path, "stash", "list") or (gitdir / "worktrees").exists():
            raise DevtoolError(f"stash or linked worktree at {path}")
        for head in (gitdir / "modules").rglob("HEAD"):
            if (head.parent / "objects").is_dir() and head.parent.resolve() not in modules:
                raise DevtoolError(f"unverified submodule data at {head.parent}")


def track_selected_branch(path, branch):
    # A single-branch clone needs a persistent mapping for later fetch and pull.
    # Leave wildcard, negative and other custom fetch rules alone.
    if not git(path, "config", "--default", "", "--get", "remote.origin.fetch"):
        return
    rules = git(path, "config", "--get-all", "remote.origin.fetch").splitlines()
    for rule in rules:
        source, _, target = rule.partition(":")
        name = source.removeprefix("+refs/heads/")
        if (name == source or "*" in name or name == branch or
                target != f"refs/remotes/origin/{name}"):
            return
    git(path, "remote", "set-branches", "--add", "origin", branch)


def repository(path, source, action):
    physical(path)
    if not path.exists() and action == "download":
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            checkout = Path(temp) / "checkout"
            git(path.parent, "clone", "--no-recurse-submodules", "--single-branch", "--branch", source.branch,
                "--", source.url, str(checkout))
            if git(checkout, "branch", "--show-current") != source.branch:
                raise DevtoolError(f"expected a branch at {path}")
            if source.submodules:
                prepare(checkout)
            if path.exists() or path.is_symlink():
                raise DevtoolError(f"destination appeared: {path}")
            checkout.rename(path)
        return
    verify_root(path)
    if git(path, "config", "--get", "remote.origin.url") != source.url:
        raise DevtoolError(f"origin mismatch: {path}")
    branch = source.branch
    current = git(path, "branch", "--show-current")
    switching = current != branch
    if action == "remove" and switching:
        raise DevtoolError(f"unexpected branch: {path}")
    if action == "download" and not switching:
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
    git(path, "check-ref-format", "refs/heads/" + branch)
    protect(path, switching=switching and action == "download")
    local = f"refs/heads/{branch}"
    remote = f"refs/remotes/origin/{branch}"
    exists = not switching or local in git(path, "for-each-ref", "--format=%(refname)", local).splitlines()
    if action == "update" or not exists:
        git(path, "fetch", "--no-tags", "origin", f"{local}:{remote}")
    if action == "update" and exists:
        git(path, "merge-base", "--is-ancestor", local, remote)
    if switching:
        if not exists:
            track_selected_branch(path, branch)
        args = [branch] if exists else ["-c", branch, remote]
        git(path, "switch", "--no-overwrite-ignore", "--no-guess", *args)
        print(f"switch {path}: {current or 'detached HEAD'} -> {branch}")
    if action == "update" and exists:
        git(path, "merge", "--ff-only", "--no-overwrite-ignore", remote)
    if source.submodules:
        prepare(path, update=True)
