"""Local executable resolution and non-mutating command checks."""
from __future__ import annotations

import os
from pathlib import Path
import shutil

from ..model import Plan, Step


def command_path(step: Step, env):
    command = step.argv[0]
    if os.sep in command:
        candidate = Path(command)
        path = candidate if candidate.is_absolute() else step.cwd / candidate
        return str(path) if path.is_file() and os.access(path, os.X_OK) else None
    # PATH may contain entries relative to the step's working directory.
    search = os.pathsep.join(str(Path(entry) if Path(entry).is_absolute() else step.cwd / entry)
                             for entry in env.get("PATH", os.defpath).split(os.pathsep))
    return shutil.which(command, path=search)


def inspect_plan(plan: Plan):
    """Read-only local preflight; missing generated paths are reported, not created."""
    result = []
    for step in plan.all_steps():
        env = {**os.environ, **step.env}
        missing = [name for name in step.secret_env.values() if not os.environ.get(name)]
        tools = set(step.tools)
        if plan.components and step.task in plan.components["operations"]:
            # The compiler command is resolved in the builder, not on the host.
            tools.update(("docker", "git"))
            available = True
        elif plan.components and step.task in plan.components["actions"]:
            # Registered controller actions have no external executable of that name.
            available = True
            if step.task == "build.image":
                tools.add("docker")
                tools.update(spec["image"][0] for spec in plan.components["components"].values())
        else:
            available = bool(command_path(step, env))
        result.append({"task": step.task, "index": step.index,
                       "cwd_exists": step.cwd.is_dir(), "command_available": available,
                       "missing_secret_references": missing,
                       "missing_tools": [tool for tool in sorted(tools) if not shutil.which(tool, path=env.get("PATH"))]})
    return result
