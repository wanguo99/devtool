"""Select modules independently while preserving in-module dependencies."""
from dataclasses import dataclass, field
import re

from ..model import DevtoolError
from ..runtime.compose import RESTRICTION, compose


ACTIVATION = {"install", "update", "start"}
ACTIONS = ACTIVATION | {"restart", "stop", "clean", "status", "logs"}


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

    def render(self, identities, *, test_only=None, offline_only=None):
        doc = compose(self.settings, self.device, self.services, self.files, identities)[0]
        if test_only is not None or offline_only is not None:
            if type(test_only) is not bool or type(offline_only) is not bool:
                raise DevtoolError("expected both verified deployment restrictions")
            policy = "offline" if offline_only or self.settings.get("offline_only") else "test" if test_only else "normal"
            for row in doc["services"].values():
                row["labels"] = {**row["labels"], RESTRICTION: policy}
        return doc

    def transfers(self, identities):
        """Map each distinct verified identity to one selected source key."""
        doc = self.render(identities)
        result = {}
        for key, row in doc["services"].items():
            result.setdefault(row["image"], self.services[key]["image"])
        return result


def plan(decoded, action, task=None):
    device, settings, modules, files, private_values = decoded
    modules = modules.copy()
    if action not in ACTIONS or task is not None and task not in modules:
        raise DevtoolError("unknown deployment action or module")
    group = modules.pop("all")["dependencies"]
    if set(group) != modules.keys() or len(group) != len(modules):
        raise DevtoolError("all must list each deployment module once")
    ordered = order({key: modules[key] for key in group})
    names, services = set(), {}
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
                if action == "restart":
                    if service.get("oneshot"):
                        continue
                    command = modules[module]["restart"]
                    if not command:
                        raise DevtoolError(f"missing restart command for {module}")
                    dependencies = [d for d in service["dependencies"] if not rows[d].get("oneshot")]
                    service = {**service, "dependencies": dependencies, "restart_argv": tuple(command.split()[2:])}
                services[key] = service
    selected = ordered if task in (None, "all") else [task]
    if action in ("stop", "clean"):
        selected.reverse()
        services = dict(reversed(services.items()))
    document, checks, private = compose(settings, device, services, files)
    return Deployment(device, settings, selected, services, document, checks, private, private_values)
