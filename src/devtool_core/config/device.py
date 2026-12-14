"""Decode a merged DEPLOY entry without inspecting BUILD or contacting its host."""
import re
from pathlib import PurePosixPath

from ..model import DevtoolError, ID, strings, text
from ..runtime.device_fields import bindings
from .parameters import expand
from .schema import fields, mapping

ACTIVATION = {"install", "update", "start"}
ACTIONS = ACTIVATION | {"stop", "clean", "status", "logs"}


def name(value, label):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise DevtoolError(f"invalid {label}")
    return value


def ordinary(value, public, label):
    if isinstance(value, dict):
        return {k: ordinary(v, public, f"{label}.{k}") for k, v in value.items()}
    if isinstance(value, list):
        return [ordinary(v, public, label) for v in value]
    if isinstance(value, str):
        return expand(value, public, label)
    if type(value) in (bool, int, float):
        return value
    raise DevtoolError(f"invalid {label}")


def decode(data):
    fields(data, {"device", "deployment", "tasks"}, "DEPLOY")
    device = mapping(data.get("device"), "device")
    config = fields(data.get("deployment"), {"runtime_profile", "project", "root", "public",
                                             "networks", "volumes", "files", "required"}, "deployment")
    name(config.get("runtime_profile"), "runtime_profile")
    for key in ("networks", "volumes", "public", "files", "required"):
        mapping(config.get(key, {}), key)
    public, files = bindings(data)
    settings = ordinary({k: v for k, v in config.items() if k not in ("public", "files")},
                        public, "deployment")
    settings["files"] = config.get("files", {})
    root = text(settings.get("root"), "deployment.root")
    if (not re.fullmatch("/[A-Za-z0-9_./-]+", root) or root.startswith("//")
            or str(PurePosixPath(root)) != root or ".." in PurePosixPath(root).parts):
        raise DevtoolError("expected canonical deployment.root below /")
    if not re.fullmatch("[a-z0-9][a-z0-9_-]*", text(settings.get("project"), "deployment.project")):
        raise DevtoolError("invalid deployment.project")
    for action, grants in settings.get("required", {}).items():
        if action not in ACTIONS:
            raise DevtoolError("unknown grant action")
        for grant in strings(grants, "required grants"):
            name(grant, "grant")

    modules, seen = {}, set()
    for module, task in mapping(data.get("tasks"), "tasks").items():
        name(module, "module")
        fields(task, {"deploy"}, module)
        row = fields(task.get("deploy"), {"dependencies", "services"}, module + ".deploy")
        deps = strings(row.get("dependencies", []), module + ".dependencies")
        services = {}
        for key, service in mapping(row.get("services", {}), "services").items():
            name(key, "service")
            if key in seen:
                raise DevtoolError(f"duplicate service {key}")
            seen.add(key)
            fields(service, {"image", "dependencies", "oneshot", "command", "check", "container"}, key)
            if type(service.get("oneshot", False)) is not bool:
                raise DevtoolError(f"invalid oneshot for {key}")
            for command in ("command", "check"):
                if command == "command" or command in service:
                    body = text(service.get(command), f"{key}.{command}")
                    if not body.strip() or "{{" in body:
                        raise DevtoolError(f"invalid {key}.{command}")
            item = ordinary({k: v for k, v in service.items() if k not in ("command", "check")}, public, key)
            name(item.get("image"), "image key")
            mapping(item.get("container"), key + ".container")
            item["dependencies"] = strings(item.get("dependencies", []), key + ".dependencies")
            services[key] = {**service, **item}
        if (module == "all") == bool(services):
            raise DevtoolError("all is a group and each module must declare services")
        modules[module] = {"dependencies": deps, "services": services}
    if "all" not in modules or not modules["all"]["dependencies"]:
        raise DevtoolError("missing tasks.all.deploy.dependencies")
    return device, settings, modules, files
