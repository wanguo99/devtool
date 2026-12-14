"""Project output paths and guarded cleanup."""
import shutil
from ..model import DevtoolError


def physical(path):
    if path.resolve() != path:
        raise DevtoolError(f"symlinked directory: {path}")
    return path


def distclean(config):
    paths = [physical(config.output / name) for name in ("build", "target")]
    for path in paths:
        if path.exists() and not path.is_dir():
            raise DevtoolError(f"expected directory: {path}")
    for path in paths:
        if path.exists():
            shutil.rmtree(path)
