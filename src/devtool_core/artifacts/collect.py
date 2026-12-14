"""Copy declared files without following destination symlinks."""
import shutil
from ..model import DevtoolError
from ..runtime.output import physical


def collect(build, target, mappings, written):
    links = []

    def copy(src, dst, source_root, destination_root):
        physical(dst.parent)
        if dst in written:
            raise DevtoolError(f"duplicate artifact: {dst}")
        if src.is_symlink():
            link = src.readlink()
            if (link.is_absolute() or not src.is_file() or
                    not src.resolve().is_relative_to(source_root)):
                raise DevtoolError(f"unsafe or broken link: {src}")
            links.append((dst, destination_root))
        elif src.is_dir():
            physical(dst)
            dst.mkdir(parents=True, exist_ok=True)
            for child in sorted(src.iterdir()):
                copy(child, dst / child.name, source_root, destination_root)
            return
        elif not src.is_file():
            raise DevtoolError(f"missing artifact: {src}")
        written.add(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        elif dst.exists():
            raise DevtoolError(f"invalid artifact destination: {dst}")
        shutil.copy2(src, dst, follow_symlinks=False)

    for src, dst in mappings:
        parent = physical(build / src.parent)
        if any(c in src.name for c in "*?["):
            files = sorted(parent.glob(src.name))
            if not files or any(item.is_dir() for item in files):
                raise DevtoolError(f"expected matching files: {build / src}")
            for item in files:
                copy(item, target / dst / item.name, parent, target / dst)
        else:
            item = build / src
            directory = item.is_dir()
            copy(item, target / dst, item if directory else build, target / dst if directory else target)
    for dst, root in links:
        if not dst.is_file() or not dst.resolve().is_relative_to(root):
            raise DevtoolError(f"unsafe or broken artifact link: {dst}")
