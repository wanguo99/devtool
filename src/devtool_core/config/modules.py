"""Expand operation-oriented task declarations into the existing task graph."""
from __future__ import annotations

from pathlib import Path

from ..model import DevtoolError, identifier, strings, text
from .schema import fields, mapping
from .tasks import environment, TASK_FIELDS


OPERATIONS = ("build", "clean", "deploy", "test", "start", "stop", "status", "logs", "update")
SOURCE_FIELDS = {"type", "url", "path", "branch", "revision", "submodules", "default", "platform"}
OPERATION_FIELDS = {*OPERATIONS, *(operation + "_commands" for operation in OPERATIONS)}
MODULE_FIELDS = {"source", "source_dependencies", "download_dependencies", "default", *OPERATION_FIELDS}


def task_leaves(tree):
    """Return leaf objects with their enclosing group names and JSON locations.

    Leaf and group names are globally unique: source checkouts and direct CLI
    selections use the leaf name, never a filesystem path derived from groups.
    """
    leaves = {}
    seen = set()
    markers = MODULE_FIELDS | TASK_FIELDS | {"groups"}
    object_fields = {"source", "env", "secret_env", "when", "manifest", "prepare", *OPERATIONS}

    def walk(nodes, parents=()):
        label = ".".join(("tasks", *parents))
        for name, value in mapping(nodes, label).items():
            identifier(name, "task or group name")
            location = label + "." + name
            if name in seen:
                raise DevtoolError(f"duplicate task or group name {name!r} at {location}")
            seen.add(name)
            spec = dict(mapping(value, location))
            if any(key in markers and (key in object_fields or not isinstance(value, dict))
                   for key, value in spec.items()):
                if name == "all" and parents:
                    raise DevtoolError("tasks.all is reserved for root aggregate recipes")
                if "groups" in spec or (isinstance(spec.get("source"), dict) and "groups" in spec["source"]):
                    raise DevtoolError(f"{location}: use nested task groups instead of groups fields")
                leaves[name] = (spec, parents, location)
            else:
                if name == "all" or not spec:
                    raise DevtoolError(f"{location}: empty or reserved task group")
                walk(spec, (*parents, name))
    walk(tree)
    return leaves


def expand_module_tasks(data: dict) -> tuple[dict, dict, tuple[str, ...]]:
    """Compile enabled task objects into ordinary operations and source recipes."""
    declared = task_leaves(data.get("tasks", {}))
    raw_tasks = {}
    disabled = []
    for name, (spec, groups, label) in declared.items():
        # A nested status operation is still a task recipe. A string at
        # module level is the availability switch, not a service command.
        status = spec.get("status", "enabled")
        if not isinstance(status, dict):
            if status not in ("enabled", "disabled"):
                raise DevtoolError(f"tasks.{name}.status must be 'enabled' or 'disabled'")
            spec.pop("status", None)
            if status == "disabled":
                if name == "all":
                    raise DevtoolError("tasks.all is an aggregate recipe; disable individual tasks instead")
                disabled.append(name)
                continue
        raw_tasks[name] = spec
    modules = {name: value for name, value in raw_tasks.items()
               if isinstance(value, dict) and set(value) & MODULE_FIELDS}
    sources = {}
    tasks = {name: value for name, value in raw_tasks.items() if name not in modules}
    commands = mapping(data.get("commands", {}), "commands")
    explicit = set(tasks) | set(commands)
    reserved = {key for name in disabled for key in
                (name, *(f"{operation}.{name}" for operation in (*OPERATIONS, "download", "download-refresh")),
                 *(f"source.{operation}.{name}" for operation in ("download", "refresh")))}
    if reserved & (explicit | set(mapping(data.get("aliases", {}), "aliases"))):
        raise DevtoolError("explicit task/alias conflicts with a disabled task")
    aggregates = {}
    references = []

    def aggregate(operation, group, key):
        aggregates.setdefault(f"{operation}.{group}", []).append(key)

    for name, raw in modules.items():
        identifier(name, "module task name")
        if name == "all" and set(raw) & {"source", "source_dependencies", "download_dependencies", "default"}:
            raise DevtoolError("tasks.all defines aggregate recipes, not another source or module")
        if name in commands:
            raise DevtoolError(f"module task {name!r} conflicts with an explicit command")
        _, groups, label = declared[name]
        spec = fields(raw, {"env", "forward_args", *MODULE_FIELDS}, label)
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
        env = environment(spec.get("env", {}), f"{label}.env")
        forward_args = spec.get("forward_args", False)
        if type(forward_args) is not bool:
            raise DevtoolError(f"{label}.forward_args must be boolean")
        refs = strings(spec.get("source_dependencies", []), f"{label}.source_dependencies")
        refs += strings(spec.get("download_dependencies", []), f"{label}.download_dependencies")
        if len(set(refs)) != len(refs) or name in refs:
            raise DevtoolError(f"duplicate source references in {label}")
        if "url" in source:
            if name in sources or name in refs:
                raise DevtoolError(f"{label}.source conflicts with source {name!r}; reference it instead")
            sources[name] = {**source, "default": included}
            if kind == "git":
                sources[name]["path"] = path
            refs = (name, *refs)
        elif any(key in source for key in ("type", "branch", "revision", "submodules", "platform")):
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
            # provides the command list and runs in the project root.
            task = dict(mapping(spec.get(operation, {}), f"{label}.{operation}"))
            if command_key in spec:
                if "commands" in task or "steps" in task:
                    raise DevtoolError(f"{label}.{command_key} conflicts with {operation} commands")
                task["commands"] = spec[command_key]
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

    # Dependencies refer only to other enabled downloadable tasks. Expand
    # transitively so shared source chains are selected once for each group.
    by_name = {name: refs for name, _, _, refs in references}
    def collect(name, chain=()):
        if name in chain:
            raise DevtoolError("cyclic source dependencies: " + " -> ".join((*chain, name)))
        closure = []
        for ref in by_name[name]:
            if ref in disabled:
                raise DevtoolError(f"task {name!r} requires disabled source task {ref!r}")
            if ref not in sources:
                raise DevtoolError(f"task {name!r} references unknown downloadable task {ref!r}")
            closure.append(ref)
            if ref != name:
                closure.extend(collect(ref, (*chain, name)))
        return list(dict.fromkeys(closure))

    for name, included, groups, refs in references:
        for ref in collect(name):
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
    return expanded, sources, tuple(disabled)
