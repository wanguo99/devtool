"""Assemble a validated project and its complete task graph."""
from __future__ import annotations

from pathlib import Path
from dataclasses import replace

from ..model import DevtoolError, Project, identifier
from ..planning.graph import TaskGraph
from .identity import configuration_name
from .device import contract
from .schema import fields, mapping
from .parameters import parse_parameters, parse_options
from .targets import parse_targets
from .tasks import parse_tasks
from .providers import extend_config
from .transfer_history import parse_transfer_history
from .prefixes import parse_prefixes
from .modules import expand_module_tasks
from ..profile import read_document, encode_document


def read_project(config: Path, *, root: Path | None = None, allow_providers=False) -> Project:
    root = (root or config.parent).resolve()
    config = config.resolve()
    data = read_document(config, root=root)
    fields(data, {"firmware", "device", "schema", "project", "defaults", "parameters", "aliases", "tasks", "targets", "providers", "commands", "options", "transfer_history", "prefixes"}, "configuration")
    effective = encode_document(data)
    name = configuration_name(data, root)
    transfer_history = parse_transfer_history(data, root)
    prefixes = parse_prefixes(data)
    defaults = fields(data.get("defaults", {}), {"module", "env"}, "defaults")
    module = identifier(defaults.get("module", "all"), "default module")
    data = extend_config(data, config, root, allow_providers, name)
    declaration, managed = contract(data)
    from .components import compile_members
    components = compile_members(data, config, root, declaration)
    data, sources, disabled = expand_module_tasks(data)
    parameters = parse_parameters(data)
    options = parse_options(data, parameters)
    targets = parse_targets(data)
    if managed.keys() & targets.keys():
        raise DevtoolError("conflicting managed target")
    targets.update(managed)
    tasks, global_env = parse_tasks(data, defaults, parameters, targets)
    if sources:
        from ..sources.groups import source_tasks
        generated = source_tasks(sources, root)
        duplicates = set(tasks) & set(generated)
        if duplicates:
            raise DevtoolError("source-generated tasks conflict with explicit tasks: " + ", ".join(sorted(duplicates)))
        tasks.update({key: replace(task, env={**global_env, **task.env}) for key, task in generated.items()})
    if not tasks and not disabled:
        raise DevtoolError("project defines no tasks")
    TaskGraph(tasks)
    aliases = dict(mapping(data.get("aliases", {}), "aliases"))
    for key, target in aliases.items():
        identifier(key, "alias")
        if key in tasks or not isinstance(target, str) or target not in tasks:
            raise DevtoolError(f"alias {key!r} conflicts with a task or points to an unknown task")
    return Project(name, root, tasks, parameters, dict(aliases), module, targets, options, transfer_history, disabled, config, prefixes, effective, declaration, components)
