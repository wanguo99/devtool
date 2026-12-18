"""Strict BUILD task decoding."""
from pathlib import Path
import re

from ..model import BuildTask, DevtoolError, Source, NAME, identifier, strings, text
from ..planning.graph import ordered
from .parameters import expand


def table(value, label, keys=None):
    if not isinstance(value, dict):
        raise DevtoolError(f"{label}: expected table")
    if keys and (unknown := value.keys() - keys):
        raise DevtoolError(f"{label}: unknown field {min(unknown)}")
    return value


def relative(value, field, *, dot=False, pattern=False):
    path = Path(value)
    if (path.is_absolute() or ".." in path.parts or (not dot and path == Path("."))
            or any(c in str(path.parent if pattern else path) for c in "*?[")):
        raise DevtoolError(f"{field}: invalid relative path")
    return path


def source_spec(source, env, label):
    table(source, label)
    kind = source.get("type", "git")
    keys = {"url", "type", "default"}
    table(source, label, keys | ({"platform"} if kind == "docker" else {"branch", "submodules"}))
    default = source.get("default", True)
    modules = source.get("submodules", False)
    if not isinstance(default, bool) or not isinstance(modules, bool):
        raise DevtoolError(f"{label}: default and submodules must be boolean")
    url = expand(source.get("url"), env, label + ".url")
    if kind == "docker":
        platform = expand(source.get("platform"), env, label + ".platform")
        if not re.fullmatch(r"[^\s-]\S*@sha256:[a-f0-9]{64}", url) or not re.fullmatch(
                r"[a-z0-9]+/[a-z0-9_]+(?:/[a-z0-9]+)?", platform):
            raise DevtoolError(f"{label}: expected fixed digest and platform")
        return Source(url, kind, default, platform=platform)
    if kind != "git":
        raise DevtoolError(f"{label}: unknown source type")
    branch = expand(source.get("branch"), env, label + ".branch")
    if branch.startswith("-") or url.startswith("-") or re.match(r"https?://[^/]+@", url, re.I):
        raise DevtoolError(f"{label}: invalid branch or URL")
    return Source(url, kind, default, branch, modules)


def decode(name, task, env):
    label = "tasks." + identifier(name, "task")
    if name in {"compile", "clean", "distclean"}:
        raise DevtoolError(f"reserved task name: {name}")
    table(task, label, {"source_dir", "source", "dependencies", "build_dir", "builder_image",
                        "build", "post_build", "clean", "distclean", "artifacts"})
    source = source_spec(task["source"], env, label + ".source") if "source" in task else None
    build = {key: value for key, value in task.items() if key not in ("source_dir", "source")}
    if not build and not source:
        raise DevtoolError(f"{label}: missing source or build")
    values = {k: expand(v, env, f"{label}.{k}") for k, v in build.items()
              if k in ("builder_image", "build_dir")}
    command = text(build["build"], label + ".build") if "build" in build else None
    clean = text(build["clean"], label + ".clean") if "clean" in build else None
    distclean = text(build["distclean"], label + ".distclean") if "distclean" in build else None
    deps = tuple(expand(d, env, label + ".dependencies")
                 for d in strings(build.get("dependencies", []), label + ".dependencies"))
    if (name == "all" and (source or command or not deps)) or (
            not command and build and (set(build) != {"dependencies"} or not deps)):
        raise DevtoolError(f"{label}: aggregate requires only dependencies")
    directory = expand(task.get("source_dir", f"source/{name}"), env, label + ".source_dir")
    checkout = relative(directory, label, dot=not source or source.type != "git")
    if checkout.parts and checkout.parts[0] in {"output", "configs", ".git"}:
        raise DevtoolError(f"{label}: reserved source directory")
    mappings = []
    if not isinstance(build.get("artifacts", []), list):
        raise DevtoolError(f"{label}.artifacts: expected array")
    for item in build.get("artifacts", []):
        table(item, label + ".artifacts", {"from", "to"})
        mappings.append(tuple(relative(expand(item.get(key), env, label + ".artifacts." + key),
                                       label, pattern=key == "from") for key in ("from", "to")))
        if mappings[-1][1].parts[0] == "build":
            raise DevtoolError(f"{label}: reserved artifact destination")
    if "build_dir" in values and relative(values["build_dir"], label).parts[0] == ".artifacts":
        raise DevtoolError("reserved build directory")
    post = text(build["post_build"], label + ".post_build") if "post_build" in build else None
    return BuildTask(name, checkout, source, deps,
                     relative(values["build_dir"], label) if "build_dir" in values else None,
                     values.get("builder_image"), command, clean, distclean, tuple(mappings), post)


def decode_tasks(data):
    table(data, "BUILD", {"env", "tasks"})
    env = table(data.get("env", {}), "env")
    for name, value in env.items():
        if not NAME.fullmatch(name) or name.startswith("DEVTOOL_") or name in {
                "SOURCE_DIR", "BUILD_DIR"}:
            raise DevtoolError(f"invalid or reserved variable {name}")
        text(value, "env." + name)
        if name == "BUILD_JOBS" and not re.fullmatch(r"[1-9][0-9]*", value):
            raise DevtoolError("env.BUILD_JOBS: expected a positive integer string")
    tasks = {name: decode(name, task, env) for name, task in table(data.get("tasks"), "tasks").items()}
    checkouts = []
    for task in tasks.values():
        if task.source and task.source.type == "git":
            path = task.source_dir
            if any(path.is_relative_to(p) or p.is_relative_to(path) for p in checkouts):
                raise DevtoolError(f"overlapping source directory {path}")
            checkouts.append(path)
    ordered(tasks, [t.name for t in tasks.values() if t.build or t.dependencies])
    return tasks
