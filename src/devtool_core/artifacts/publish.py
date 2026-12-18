"""Serialize project readers and writers and publish one task's declared files."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil

from .collect import collect
from ..model import DevtoolError
from ..runtime.output import physical


def checked(root, relative):
    path = Path(relative)
    if not path.parts or path.is_absolute() or ".." in path.parts or path.parts[0] == "build":
        raise DevtoolError(f"unsafe artifact path: {path}")
    physical(root / path.parent)
    return root / path


def rollback(root, txn):
    journal = txn / "pending"
    if journal.exists() and (txn / "next").exists():
        for rel, existed in reversed(json.loads(physical(journal).read_bytes()).items()):
            old = checked(txn / "old", rel)
            dst = checked(root, rel)
            if os.path.lexists(old):
                old.replace(dst)
            elif not existed:
                dst.unlink(missing_ok=True)
    shutil.rmtree(txn)


@contextmanager
def project_lock(root, *, reader=False):
    physical(root)
    if not reader:
        root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if reader else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DevtoolError(f"output busy: {root}") from None
        state = physical(root / "build/.artifacts")
        txn = physical(state / "transaction")
        if txn.exists():
            if reader:
                raise DevtoolError("interrupted artifact collection, rebuild first")
            rollback(root, txn)
        yield
    finally:
        os.close(fd)


def publish(root, name, build, mappings):
    state = physical(root / "build/.artifacts")
    index = physical(state / "files.json")
    owners = json.loads(index.read_bytes()) if index.exists() else {}
    prior = {k for k, owner in owners.items() if owner == name}
    if not prior and not mappings:
        return
    txn = physical(state / "transaction")
    txn.mkdir(mode=0o700, parents=True)
    stage = txn / "stage"
    written = set()
    try:
        collect(build, stage, mappings, written, root)
        current = {str(path.relative_to(stage)) for path in written}
        changes = {}
        for rel in sorted(current | prior):
            path = checked(root, rel)
            if rel in owners and owners[rel] != name:
                raise DevtoolError(f"duplicate artifact: {path} ({owners[rel]})")
            if path.is_dir() and not path.is_symlink():
                raise DevtoolError(f"invalid artifact destination: {path}")
            if rel in prior and rel in current and not path.is_symlink() and path.is_file() and path.samefile(stage / rel):
                continue
            changes[rel] = os.path.lexists(path)
            if rel in current:
                owners[rel] = name
            else:
                del owners[rel]
        for directory in stage.rglob("*"):
            if not directory.is_symlink() and directory.is_dir():
                physical(root / directory.relative_to(stage)).mkdir(parents=True, exist_ok=True)
        (txn / "next").write_text(json.dumps(owners, sort_keys=True))
        (txn / "plan").write_text(json.dumps(changes))
        (txn / "plan").replace(txn / "pending")
        for rel, exists in changes.items():
            dst = checked(root, rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if exists:
                old = txn / "old" / rel
                old.parent.mkdir(parents=True, exist_ok=True)
                dst.replace(old)
            if rel in current:
                (stage / rel).replace(dst)
        (txn / "next").replace(index)
    finally:
        rollback(root, txn)
