"""Run each selected build exactly once in dependency order."""
import sys

from ..artifacts.collect import collect
from ..runtime.output import distclean
from .component_build import execute


def run_build(args, config, tasks):
    field = "build_command" if args.action == "compile" else args.action + "_command"
    written = set()
    for task in tasks:
        command = getattr(task, field)
        if not command:
            continue
        print(f"{args.action} {task.name}", flush=True)
        status, build = execute(config, task, args, command)
        if status:
            print(f"{task.name}: exit {status}", file=sys.stderr)
            return status if status > 0 else 128 - status
        if args.action == "compile":
            collect(build, config.output / "target", task.artifacts, written)
    if args.action == "distclean" and args.task is None:
        distclean(config)
    return 0
