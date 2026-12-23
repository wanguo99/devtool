"""Select modules independently while preserving in-module dependencies."""
from dataclasses import dataclass, field
import re

from ..model import DevtoolError
from ..runtime.compose import compose
from ..runtime.docker import DOCKER_ACTIONS


ACTIONS = {"install", "update", "clean"}


def order(rows):
    result, active = [], set()

    def visit(key):
        if key in active or key not in rows:
            raise DevtoolError(f"cyclic or unknown deployment dependency {key}")
        if key in result:
            return
        active.add(key)
        for dep in rows[key]["dependencies"]:
            visit(dep)
        active.remove(key)
        result.append(key)

    for key in rows:
        visit(key)
    return result


@dataclass(repr=False)
class Deployment:
    device: dict
    settings: dict
    modules: list
    services: dict
    document: dict
    checks: dict
    files: dict = field(repr=False)
    private_values: set = field(repr=False)
    file_tasks: dict
    requires_files: dict
    required_links: dict
    all_services: bool
    file_scope: dict = field(default_factory=dict)

    def render(self, identities):
        return compose(self.settings, self.device, self.services, self.files, identities)[0]

    def transfers(self, identities):
        """Map each distinct verified identity to one selected source key."""
        doc = self.render(identities)
        result = {}
        for key, row in doc["services"].items():
            result.setdefault(row["image"], self.services[key]["image"])
        return result


def module_order(modules):
    group = modules["all"]["dependencies"]
    services = {key: row for key, row in modules.items() if key != "all" and "files" not in row}
    if set(group) != services.keys() or len(group) != len(services):
        raise DevtoolError("all must list each deployment module once")
    return order({key: services[key] for key in group})


def plan(decoded, action, task=None):
    device, settings, modules, files, private_values = decoded
    if action not in ACTIONS | DOCKER_ACTIONS.keys() or task is not None and task not in modules:
        raise DevtoolError("unknown deployment action or module")
    ordered = module_order(modules)
    mappings = {k: row for k, row in modules.items() if "files" in row}
    if task in mappings and action not in ACTIONS:
        raise DevtoolError(f"{task}: file tasks support install, update and clean")
    names, services, required, links = set(), {}, {}, {}
    containers = {}
    for module in ordered:
        entry = modules[module]
        for path in entry["requires_files"]:
            source = next((key for key, row in mappings.items()
                           if path in row["links"] or path.startswith(tuple(row["provides"]))), None)
            if not source:
                raise DevtoolError(f"{module}: no file mapping for {path}")
            if action in ("install", "update") and task in (None, "all", module):
                required[path] = source
                if path in mappings[source]["links"]:
                    links[path] = mappings[source]["links"][path]
    sync = {k: row for k, row in mappings.items()
            if k == task or (task in (None, "all") and action in row["default_actions"])
            or (action == "install" and k in required.values())}
    for module in ordered:
        rows = modules[module]["services"]
        for key in order(rows):
            container = rows[key]["container"].get("container_name")
            if (not isinstance(container, str) or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]*", container)
                    or container in names):
                raise DevtoolError("invalid or duplicate container name")
            names.add(container)
            containers[key] = container
            if task in (None, "all", module):
                service = rows[key]
                services[key] = {**service, "module": module,
                                 "module_dependencies": modules[module]["dependencies"],
                                 "operation": modules[module]["commands"].get(action)}
    selected = ordered if task in (None, "all") else [task]
    if action == "clean":
        selected = selected[::-1]
        services = dict(reversed(services.items()))
    document, checks, private = compose(settings, device, services, files)
    return Deployment(device, settings, selected, services, document, checks, private, private_values, sync, required,
                      links, task in (None, "all"), containers if sync and not services else {})
