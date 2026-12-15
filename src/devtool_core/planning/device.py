"""Select modules independently while preserving in-module dependencies."""
from dataclasses import dataclass, field
import re

from ..model import DevtoolError
from ..runtime.compose import compose


ACTIONS = {"install", "update", "start", "restart", "stop", "clean", "status", "logs"}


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
    if action not in ACTIONS or task is not None and task not in modules:
        raise DevtoolError("unknown deployment action or module")
    ordered = module_order(modules)
    mappings = {k: row["files"] for k, row in modules.items() if "files" in row}
    if task in mappings and action != "update":
        raise DevtoolError(f"{task}: file tasks use deploy update")
    names, services, required = set(), {}, {}
    for module in ordered:
        entry = modules[module]
        for path in entry["requires_files"]:
            source = next((key for key, pairs in mappings.items() for _, dst in pairs
                           if path == dst or (dst.endswith("/") and path.startswith(dst))), None)
            if not source:
                raise DevtoolError(f"{module}: no file mapping for {path}")
            if action in ("install", "update") and task in (None, "all", module):
                required[path] = source
    sync = {k: pairs for k, pairs in mappings.items()
            if k == task or (action == "install" and (task in (None, "all") or k in required.values()))}
    for module in ordered:
        rows = modules[module]["services"]
        for key in order(rows):
            container = rows[key]["container"].get("container_name")
            if (not isinstance(container, str) or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]*", container)
                    or container in names):
                raise DevtoolError("invalid or duplicate container name")
            names.add(container)
            if task in (None, "all", module):
                service = rows[key]
                if action in ("start", "restart") and service.get("oneshot"):
                    continue
                deps = [d for d in service["dependencies"]
                        if action not in ("start", "restart") or not rows[d].get("oneshot")]
                services[key] = {**service, "dependencies": deps, "module": module,
                                 "module_dependencies": modules[module]["dependencies"],
                                 "operation": modules[module]["commands"].get(action)}
    selected = ordered if task in (None, "all") else [task]
    if action in ("stop", "clean"):
        selected.reverse()
        services = dict(reversed(services.items()))
    document, checks, private = compose(settings, device, services, files)
    return Deployment(device, settings, selected, services, document, checks, private, private_values, sync, required)
