"""Route commands to the selected configuration or read-only task listing."""
from ..config.selection import catalog, configure, selection
from ..config.loader import load


def run(root, args):
    if args.group == "docker":
        from ..artifacts.docker import export
        return export(args)
    entries = catalog(root)
    if args.group == "config":
        return configure(root, entries, args)
    if args.group == "list":
        from .listing import list_tasks
        return list_tasks(root, entries, args)
    kind = "deploy" if args.group == "deploy" else "build"
    config = load(root, selection(root, entries, kind, getattr(args, kind + "_profile")))
    if kind == "deploy":
        output = None
        if args.action in ("install", "update"):
            project = selection(root, entries, "build", args.build_profile).stem
            output = root / "output" / project
        from .managed import run_deploy
        if output and output.is_dir() and not args.dry_run:
            from ..artifacts.publish import project_lock
            with project_lock(output, reader=True):
                return run_deploy(args, config, output, entries["deploy"])
        return run_deploy(args, config, output, entries["deploy"])
    if args.group in ("build", "clean", "distclean"):
        from ..execution.runner import run_build
        from ..planning.graph import build_order
        return run_build(args, config, build_order(args, config))
    from ..sources.groups import run_source
    return run_source(args, config)
