"""Source and packaged command entry point."""
import sys
from pathlib import Path
from ..model import DevtoolError
from .arguments import parse
from .workflow import run


def main(argv=None):
    try:
        args = parse(argv)
        if args.usage_help:
            args.usage_help()
            return 0
        root = Path(args.project or ".").resolve()
        if not args.project:
            root = next((p for p in (root, *root.parents) if (p / "configs").is_dir()), root)
        if not root.is_dir() or (root / "output").is_symlink():
            raise DevtoolError("invalid project or symlinked output")
        return run(root, args)
    except (EOFError, KeyboardInterrupt):
        print("cancelled", file=sys.stderr)
        return 130
    except (DevtoolError, OSError) as exc:
        print(f"devtool: {exc}", file=sys.stderr)
        return 2
