"""Run each selected build exactly once in dependency order."""
import sys

from ..artifacts.publish import project_lock, publish
from ..runtime.output import distclean
from .component_build import execute


def run_build(args, config, tasks):
    with project_lock(config.output):
        return _execute(args, config, tasks)


def _execute(args, config, tasks):
    for task in tasks:
        command = getattr(task, args.action)
        if not command:
            if args.action != "build":
                publish(config.output, task.name, None, ())
            continue
        print(f"======== {args.action}-{task.name} ========", flush=True)
        status, build = execute(config, task, args, command)
        if not status and args.action == "build" and task.post_build:
            status, build = execute(config, task, args, task.post_build, host=True)
        if status:
            print(f"{task.name}: exit {status}", file=sys.stderr)
            return status if status > 0 else 128 - status
        publish(config.output, task.name, build, task.artifacts if args.action == "build" else ())
    if args.action == "distclean" and args.task is None:
        distclean(config)
    return 0
