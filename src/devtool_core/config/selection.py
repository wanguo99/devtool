"""Select entries by short name. Never replace a regular file."""
import os
from pathlib import Path
import re
import tempfile

from ..model import DevtoolError
from .loader import load

KINDS = ("build", "deploy")


def catalog(root):
    names = set()
    entries = {k: {} for k in KINDS}
    for kind in KINDS:
        directory = root / "configs" / kind
        if directory.resolve() != directory:
            raise DevtoolError(f"unsafe config directory: {directory}")
        for path in sorted(directory.glob("*.toml")):
            if not re.fullmatch("[a-z0-9]+(-[a-z0-9]+)*", path.stem) or path.is_symlink() or not path.is_file():
                raise DevtoolError(f"invalid configuration: {path}")
            if path.stem in names:
                raise DevtoolError(f"duplicate configuration: {path.stem}")
            names.add(path.stem)
            if path.stem != kind + "-baseline":
                entries[kind][path.stem] = path
    return entries


def selection(root, entries, kind, name=None, optional=False):
    if name is not None:
        if name not in entries[kind]:
            raise DevtoolError(f"unknown {kind} configuration: {name}")
        return entries[kind][name]
    link = root / "output" / f"{kind}.toml"
    if not link.is_symlink():
        if optional and not link.exists():
            return None
        raise DevtoolError(f"missing {kind} selection: run config set --{kind}")
    target = link.readlink()
    path = entries[kind].get(target.stem)
    if not path or target != Path(os.path.relpath(path, link.parent)):
        raise DevtoolError(f"invalid {kind} selection: {link}")
    return path


def choose(kind, choices):
    if not choices:
        raise DevtoolError(f"no {kind} entries")
    print(f"Select {kind} (0 to cancel)")
    for i, name in enumerate(choices, 1):
        print(f"{i}. {name}")
    while True:
        value = input("> ").strip()
        if value in ("0", "q"):
            raise EOFError
        if value in map(str, range(1, len(choices) + 1)):
            return list(choices)[int(value) - 1]


def save(output, changes):
    for link in changes:
        if link.exists() and not link.is_symlink():
            raise DevtoolError(f"refusing to replace {link}")
    if not output.exists() and not any(changes.values()):
        return
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        old = {}
        try:
            for link, path in changes.items():
                backup = Path(temp) / link.name
                if link.is_symlink():
                    backup.symlink_to(link.readlink())
                if path:
                    stage = backup.with_suffix(".new")
                    stage.symlink_to(os.path.relpath(path, output))
                    stage.replace(link)
                else:
                    link.unlink(missing_ok=True)
                old[link] = backup
        except BaseException:
            for link, backup in old.items():
                if backup.is_symlink():
                    backup.replace(link)
                else:
                    link.unlink(missing_ok=True)
            raise


def configure(root, entries, args):
    if args.action == "show":
        for kind in KINDS:
            path = selection(root, entries, kind, optional=True)
            print(f"{kind.upper()}: {path or '(unset)'}")
            if kind == "build" and path:
                output = root / "output" / path.stem
                print(f"output: {output}\nimage: {output / 'image'}")
        return 0
    requested = [k for k in KINDS if getattr(args, k) is not None] or KINDS
    changes = {}
    for kind in requested:
        path = None
        if args.action == "set":
            values = getattr(args, kind)
            if values and len(values) > 1:
                raise DevtoolError(f"specify --{kind} once")
            name = values[0] if values and values[0] is not None else choose(kind, entries[kind])
            path = selection(root, entries, kind, name)
            load(root, path)
        changes[root / "output" / f"{kind}.toml"] = path
    save(root / "output", changes)
    return 0
