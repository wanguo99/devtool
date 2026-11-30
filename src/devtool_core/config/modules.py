"""Expand operation-oriented task declarations into the existing task graph."""
from __future__ import annotations

from pathlib import Path

from ..model import DevtoolError, identifier, strings, text
from .schema import fields, mapping
from .tasks import environment


OPERATIONS = ("build", "clean", "deploy", "test", "start", "stop", "status", "logs")
SOURCE_FIELDS = {"type", "url", "path", "branch", "revision", "submodules", "groups", "default", "aliases", "platform"}
OPERATION_FIELDS = {*OPERATIONS, *(operation + "_commands" for operation in OPERATIONS)}
MODULE_FIELDS = {"source", "sources", "groups", "default", *OPERATION_FIELDS}


def expand_module_tasks(data: dict) -> tuple[dict, bool]:
    """A module-style [tasks.NAME] is shorthand, not a second executor."""
    raw_tasks = mapping(data.get("tasks", {}), "tasks")
    modules = {name: value for name, value in raw_tasks.items()
               if isinstance(value, dict) and set(value) & MODULE_FIELDS}
    if not modules:
        return data, False

    sources = dict(mapping(data.get("sources", {}), "sources"))
    tasks = {name: value for name, value in raw_tasks.items() if name not in modules}
    commands = mapping(data.get("commands", {}), "commands")
    explicit = set(tasks) | set(commands)
    aggregates = {}
    references = []

    def aggregate(operation, group, key):
        aggregates.setdefault(f"{operation}.{group}", []).append(key)

    for name, raw in modules.items():
        identifier(name, "module task name")
        if name == "all" and set(raw) & {"source", "sources", "groups", "default"}:
            raise DevtoolError("tasks.all defines aggregate recipes, not another source or module")
        if name in commands:
            raise DevtoolError(f"module task {name!r} conflicts with an explicit command")
        label = f"tasks.{name}"
        spec = fields(raw, {"cwd", "env", "forward_args", *MODULE_FIELDS}, label)
        source = fields(spec.get("source", {}), SOURCE_FIELDS, f"{label}.source")
        kind = source.get("type", "git")
        path = text(source.get("path", "source/" + name if "url" in source and kind == "git" else "."),
                    f"{label}.source.path")
        relative = Path(path)
        if relative.is_absolute() or ".." in relative.parts or ".git" in relative.parts or "{{" in path:
            raise DevtoolError(f"{label}.source.path must be a fixed project-relative directory")
        included = spec.get("default", source.get("default", True))
        if type(included) is not bool or ("default" in source and
                (type(source["default"]) is not bool or source["default"] != included)):
            raise DevtoolError(f"{label}.default must be a consistent boolean")
        groups = tuple(dict.fromkeys((*strings(spec.get("groups", []), f"{label}.groups"),
                                      *strings(source.get("groups", []), f"{label}.source.groups"))))
        for group in groups:
            identifier(group, "module group")
            if group == "all" or (group in modules and group != name):
                raise DevtoolError(f"module group {group!r} conflicts with a module or reserved name")
        env = environment(spec.get("env", {}), f"{label}.env")
        forward_args = spec.get("forward_args", False)
        if type(forward_args) is not bool:
            raise DevtoolError(f"{label}.forward_args must be boolean")
        cwd = text(spec.get("cwd", path), f"{label}.cwd")
        refs = strings(spec.get("sources", []), f"{label}.sources")
        if len(set(refs)) != len(refs):
            raise DevtoolError(f"duplicate source references in {label}")
        if "url" in source:
            if name in sources or name in refs:
                raise DevtoolError(f"{label}.source conflicts with source {name!r}; reference it instead")
            sources[name] = {**source, "default": included}
            if kind == "git":
                sources[name]["path"] = path
            refs = (name, *refs)
        elif any(key in source for key in ("type", "branch", "revision", "submodules", "aliases", "platform")):
            raise DevtoolError(f"{label}.source requires url for Git/Docker options")
        references.append((name, included, groups, refs))

        configured = False
        for operation in OPERATIONS:
            command_key = operation + "_commands"
            if operation not in spec and command_key not in spec:
                continue
            configured = True
            key = f"{operation}.{name}"
            if key in explicit:
                raise DevtoolError(f"module operation {key!r} conflicts with an explicit task")
            # Per-operation tables can set the existing full task fields, for
            # example a remote target or transfers. The simple form merely
            # provides the command list and inherits the module's directory.
            task = dict(mapping(spec.get(operation, {}), f"{label}.{operation}"))
            if command_key in spec:
                if "commands" in task or "steps" in task:
                    raise DevtoolError(f"{label}.{command_key} conflicts with {operation} commands")
                task["commands"] = spec[command_key]
            task.setdefault("cwd", cwd if task.get("target", "local") == "local" else ".")
            task.setdefault("forward_args", forward_args)
            task["env"] = {**env, **environment(task.get("env", {}), f"{label}.{operation}.env")}
            task.setdefault("description", f"{operation} module {name}")
            tasks[key] = task
            if included and name != "all":
                aggregate(operation, "all", key)
            for group in groups:
                if group != name:
                    aggregate(operation, group, key)
        if not refs and not configured:
            raise DevtoolError(f"{label} declares neither sources nor an operation")

    # Module references can point to a shared entry declared anywhere in the
    # same catalog, including another module's inline Git source.
    for name, included, groups, refs in references:
        for ref in refs:
            identifier(ref, "module source reference")
            if ref not in sources:
                raise DevtoolError(f"module {name!r} references unknown source {ref!r}")
            source = dict(mapping(sources[ref], f"sources.{ref}"))
            existing = strings(source.get("groups", []), f"sources.{ref}.groups")
            source["groups"] = list(dict.fromkeys((*existing, name, *groups)))
            # A shared source required by a default module participates in
            # download all even if not independently selected by default.
            if included and type(source.get("default", True)) is bool:
                source["default"] = True
            sources[ref] = source

    aliases = dict(mapping(data.get("aliases", {}), "aliases"))
    for key, dependencies in aggregates.items():
        if key not in explicit and key not in tasks:
            if len(dependencies) == 1 and tasks[dependencies[0]].get("forward_args") is True:
                if key in aliases:
                    raise DevtoolError(f"module group {key!r} conflicts with an explicit alias")
                aliases[key] = dependencies[0]
            else:
                tasks[key] = {"description": f"run module group {key}", "dependencies": dependencies}

    expanded = {**data, "tasks": tasks, "aliases": aliases}
    if sources or "sources" in data:
        expanded["sources"] = sources
    return expanded, True
