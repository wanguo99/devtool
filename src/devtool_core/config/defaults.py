"""Per-output-root choices. Readers never create state or follow a device link chain."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import tempfile

from ..model import DevtoolError
from ..runtime.output import output_root, prepare_output

PROFILE = ".profile.toml"
DEVICE = ".device.toml"
BOTH = (PROFILE, DEVICE)
PENDING = ".selection-pending"


@contextmanager
def _lock(directory, write=False, keys=BOTH):
    path = directory / ".devtool-output.lock"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if write or any((directory / key).is_symlink() for key in keys):
            raise DevtoolError("unmanaged configuration links; check the output root") from None
        yield False
        return
    with os.fdopen(fd, "rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield True


def _links(directory, keys):
    links = {}
    for key in keys:
        path = directory / key
        try:
            target = os.readlink(path)
        except FileNotFoundError:
            target = None
        except OSError:
            raise DevtoolError(f"refusing non-link selection at {path}") from None
        if target is not None and os.path.isabs(target):
            raise DevtoolError(f"expected a relative selection at {path}")
        links[key] = target
    return links


def snapshot(root, keys=BOTH):
    """Read requested names together, without even opening unrelated selections."""
    directory = output_root(root)
    with _lock(directory, keys=keys) as locked:
        if not locked:
            if any((directory / key).exists() for key in keys):
                raise DevtoolError("expected managed selection links")
            return dict.fromkeys(keys)
        if directory.stat().st_mode & 0o022:
            raise DevtoolError("output directory writable by others")
        pending = directory / PENDING
        if pending.exists() or pending.is_symlink():
            raise DevtoolError("interrupted configuration change; run devtool config --clear to reset")
        return _links(directory, keys)


def target(root, link):
    if link is not None:
        return Path(os.path.abspath(output_root(root) / link))


def _install(directory, links, scratch):
    for name, value in links.items():
        dest = directory / name
        if dest.exists() and not dest.is_symlink():
            raise DevtoolError(f"refusing to replace {dest}")
        if value is None:
            dest.unlink(missing_ok=True)
        else:
            temp = scratch / name
            temp.unlink(missing_ok=True)
            temp.symlink_to(value)
            os.replace(temp, dest)


def save(root, before, choices):
    """Compare under the output lock. A pending marker prevents mixed reads after a crash."""
    directory = prepare_output(root)
    pending = directory / PENDING
    with _lock(directory, write=True):
        old = _links(directory, BOTH)
        if before is not None and (old != before or pending.exists()):
            raise DevtoolError("selection changed during configuration; retry devtool config")
        if pending.is_symlink() or (pending.exists() and not pending.is_file()):
            raise DevtoolError("unsafe selection transaction marker")
        new = {key: os.path.relpath(path, directory) if path else None for key, path in choices.items()}
        changes = {key: value for key, value in new.items() if value != old[key]}
        if not changes and not pending.exists():
            return
        with tempfile.TemporaryDirectory(prefix=".selection-", dir=directory) as temp:
            scratch = Path(temp)
            interrupted = pending.exists()
            if not interrupted:
                pending.touch(mode=0o600, exist_ok=False)
            try:
                _install(directory, changes, scratch)
            except BaseException:
                if not interrupted:
                    _install(directory, {key: old[key] for key in changes}, scratch)
                    pending.unlink()
                raise
            pending.unlink()
