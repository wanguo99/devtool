"""Project output paths and guarded cleanup."""
import shutil
import os
import stat
from ..model import DevtoolError


def physical(path):
    if path.resolve() != path:
        raise DevtoolError(f"symlinked directory: {path}")
    return path


def distclean(config):
    paths = [physical(config.output / name) for name in ("build", "target", "image")]
    for path in paths:
        if path.exists() and not path.is_dir():
            raise DevtoolError(f"expected directory: {path}")
    for path in paths:
        if path.exists():
            shutil.rmtree(path)


def output_root(root):
    return physical(root.resolve() / "output")


def secure_child(path):
    if path.resolve() != path:
        raise DevtoolError(f'unsafe symlink in output path: {path}')
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir() or path.stat().st_uid != os.getuid():
        raise DevtoolError(f'unsafe output directory: {path}')
    if path.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise DevtoolError(f'output directory writable by others: {path}')
    return path
