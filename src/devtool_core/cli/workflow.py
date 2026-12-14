"""Route each action through exactly one selected configuration."""
from ..config.selection import catalog, configure, selection
from ..config.loader import load
from ..model import DevtoolError


def run(root, args):
    entries = catalog(root)
    if args.group == "config":
        return configure(root, entries, args)
    kind = "deploy" if args.group == "deploy" else "build"
    config = load(root, selection(root, entries, kind, args.config))
    if kind == "deploy":
        image = None
        if args.action in ("install", "update"):
            project = selection(root, entries, "build").stem
            image = root / "output" / project / "image"
            if image.resolve() != image or not image.is_dir():
                raise DevtoolError(f"missing or unsafe image directory: {image}")
        try:
            from .managed import run_deploy
        except ImportError as exc:
            raise DevtoolError("deployment executor unavailable") from exc
        return run_deploy(args, config, image)
    if args.group == "build":
        from ..execution.runner import run_build
        from ..planning.graph import build_order
        return run_build(args, config, build_order(args, config))
    from ..sources.groups import run_source
    return run_source(args, config)
