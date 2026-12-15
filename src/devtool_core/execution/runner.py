"""Run each selected build exactly once in dependency order."""
import sys

from ..artifacts.collect import collect
from ..runtime.output import distclean
from .component_build import execute


def run_build(args, config, tasks):
    written = set()
    for task in tasks:
        command = getattr(task, args.action)
        if not command:
            continue
        print(f"======== task-{task.name} [{args.action}] ========", flush=True)
        status, build = execute(config, task, args, command)
        if status:
            print(f"{task.name}: exit {status}", file=sys.stderr)
            return status if status > 0 else 128 - status
        if args.action == "build":
            collect(build, config.output / "target", task.artifacts, written)
    if args.action == "distclean" and args.task is None:
        distclean(config)
    return 0
