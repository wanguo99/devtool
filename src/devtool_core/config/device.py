"""Decode a merged DEPLOY entry without inspecting BUILD or contacting its host."""
import base64
import re
from pathlib import PurePosixPath

from ..model import DevtoolError, ID, strings, text
from ..planning.device import ACTIONS
from .device_fields import bindings, private_values
from .parameters import expand
from .schema import fields, mapping


def connection(device):
    host = device.get("host")
    if not isinstance(host, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*@[a-zA-Z0-9][a-zA-Z0-9.-]*", host):
        raise DevtoolError("invalid device host")
    port = device.get("port", 22)
    key = device.get("host_key")
    if type(port) is not int or not 1 <= port <= 65535:
        raise DevtoolError("invalid device port")
    if key is not None and (not isinstance(key, str) or not re.fullmatch("ssh-ed25519 [A-Za-z0-9+/]{68}", key)
                            or not base64.b64decode(key.split()[1]).startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20")):
        raise DevtoolError("invalid device host key")
    if "password" in device:
        value = text(device["password"], "device.password")
        if len(value.encode()) > 4096 or any(c in value for c in "\r\n"):
            raise DevtoolError("invalid device password")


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
    connection(device)
    config = fields(data.get("deployment"), {"runtime_profile", "project", "root", "public",
                                             "networks", "volumes", "files", "required", "offline_only"}, "deployment")
    if type(config.get("offline_only", False)) is not bool:
        raise DevtoolError("expected boolean deployment.offline_only")
    name(config.get("runtime_profile"), "runtime_profile")
    for key in ("networks", "volumes", "public", "files", "required"):
        mapping(config.get(key, {}), key)
    public, files = bindings(data)
    settings = ordinary({k: v for k, v in config.items() if k not in ("public", "files")},
                        public, "deployment")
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
        row = fields(task, {"dependencies", "services", "restart"}, module)
        restart = row.get("restart")
        if restart is not None:
            if module == "all" or not re.fullmatch(r"docker container restart(?: --timeout [0-9]{1,5})?",
                                                   text(restart, module + ".restart")):
                raise DevtoolError(f"invalid restart command for {module}")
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
        modules[module] = {"dependencies": deps, "services": services, "restart": restart}
    if "all" not in modules or not modules["all"]["dependencies"]:
        raise DevtoolError("missing tasks.all.dependencies")
    return device, settings, modules, files, private_values(device, config.get("files", {}))
