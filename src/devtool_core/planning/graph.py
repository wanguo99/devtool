"""Stable depth-first traversal of build dependencies."""
from ..model import DevtoolError


def ordered(tasks, names):
    result, stack, seen = [], [], set()

    def visit(name):
        if name in seen:
            return
        if name in stack:
            raise DevtoolError("dependency cycle: " + " -> ".join(stack + [name]))
        if name not in tasks or not (tasks[name].build_command or tasks[name].dependencies):
            raise DevtoolError(f"unknown build task {name}")
        stack.append(name)
        for dependency in tasks[name].dependencies:
            visit(dependency)
        stack.pop()
        seen.add(name)
        if tasks[name].build_command:
            result.append(tasks[name])

    for name in names:
        visit(name)
    return result


def build_order(args, config):
    if args.action == "distclean":
        return []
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
    return tasks
