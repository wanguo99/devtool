"""Run each selected build exactly once in dependency order."""
import sys

from ..artifacts.collect import collect
from ..model import DevtoolError
from ..planning.graph import ordered
from ..runtime.output import distclean
from .component_build import execute


def run_build(args, config):
    if args.action == "distclean":
        distclean(config)
        return 0
    clean = args.action == "clean"
    if clean and args.task:
        task = config.tasks.get(args.task)
        if not task or not task.build_command:
            raise DevtoolError(f"unknown build task {args.task}")
        tasks = [task]
    else:
        tasks = ordered(config.tasks, [args.task or "all"])
        if clean:
            tasks.reverse()
    written = set()
    for task in tasks:
        command = task.clean_command if clean else task.build_command
        if not command:
            continue
        print(f"{args.action} {task.name}", flush=True)
        status, build = execute(config, task, args, command)
        if status:
            print(f"{task.name}: exit {status}", file=sys.stderr)
            return status if status > 0 else 128 - status
        if not clean:
            collect(build, config.output / "target", task.artifacts, written)
    return 0
