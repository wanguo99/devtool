"""Project-neutral output paths and ownership, with a read-only path resolver."""
from pathlib import Path
import hashlib
import json
import os
import stat

from ..model import DevtoolError


def layout_identity(root):
    return {'schema': 1, 'project_root': str(root.resolve()), 'uid': os.getuid()}


def workspace_key(root):
    return hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:20]


def output_root(root):
    root = root.resolve()
    inherited = os.environ.get('DEVTOOL_OUTPUT_PROJECT_ROOT')
    configured = os.environ.get('DEVTOOL_OUTPUT_ROOT', 'output') if not inherited or inherited == str(root) else 'output'
    path = root / Path(configured).expanduser()
    if not configured or '..' in path.parts or path.resolve() != path or path == root or root.is_relative_to(path):
        raise DevtoolError(f'unsafe output root: {path}')
    if path.is_relative_to(root) and path.relative_to(root).parts[0] in {'.git', 'configs', 'source'}:
        raise DevtoolError(f'output root overlaps a reserved project path: {path}')
    if path.exists() and (not path.is_dir() or path.stat().st_uid != os.getuid()):
        raise DevtoolError(f'output root belongs to another user or is not a directory: {path}; choose DEVTOOL_OUTPUT_ROOT')
    marker = path/'.devtool-output.json'
    if marker.exists() or marker.is_symlink():
        if marker.is_symlink() or not marker.is_file() or json.loads(marker.read_text()) != layout_identity(root):
            raise DevtoolError(f'output root belongs to another workspace or user: {path}')
    return path


def secure_child(path):
    if path.resolve() != path:
        raise DevtoolError(f'unsafe symlink in output path: {path}')
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir() or path.stat().st_uid != os.getuid():
        raise DevtoolError(f'unsafe output directory: {path}')
    if path.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise DevtoolError(f'output directory writable by others: {path}')
    return path


def prepare_output(root):
    path = secure_child(output_root(root))
    # O_EXCL plus a lock prevents incomplete marker reads by competing engines.
    import fcntl
    fd = os.open(path/'.devtool-output.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'r+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        marker = path/'.devtool-output.json'
        if not marker.exists():
            import tempfile
            with tempfile.NamedTemporaryFile(mode='w', dir=path, prefix='.output-', delete=False) as f:
                tmp = Path(f.name)
                json.dump(layout_identity(root), f, sort_keys=True)
                f.flush(); os.fsync(f.fileno())
            os.replace(tmp, marker)
        output_root(root)
    return path


def output_environment(root):
    base = output_root(root)
    return {f'DEVTOOL_{name.upper()}_ROOT':str(base/name) for name in ('build','target','image','state')} | {'DEVTOOL_OUTPUT_ROOT': str(base), 'DEVTOOL_OUTPUT_PROJECT_ROOT': str(root.resolve())}
