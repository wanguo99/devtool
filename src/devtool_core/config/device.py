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


def relative(value, label):
    path = PurePosixPath(text(value, label))
    if (path.is_absolute() or not path.parts or ".." in path.parts
            or str(path) != value or not re.fullmatch("[A-Za-z0-9_./-]+", value)):
        raise DevtoolError(f"invalid relative path in {label}")
    return value


def file_mappings(row, module, public, destinations):
    items = row["files"]
    if module == "all" or len(row) != 1 or not isinstance(items, list) or not items:
        raise DevtoolError(f"{module}: expected a standalone non-empty files array")
    result = []
    for item in items:
        fields(item, {"from", "to"}, module)
        src, dst = (expand(item.get(k), public, module) for k in ("from", "to"))
        if src.endswith("/") != dst.endswith("/"):
            raise DevtoolError(f"{module}: use trailing / on both directory paths")
        relative(src.removesuffix("/"), module)
        path = PurePosixPath(relative(dst.removesuffix("/"), module))
        if any(path.is_relative_to(other) or other.is_relative_to(path) for other in destinations):
            raise DevtoolError(f"{module}: overlapping file destination {dst}")
        destinations.add(path)
        result.append((src, dst))
    return result


def decode(data):
    fields(data, {"device", "deployment", "tasks"}, "DEPLOY")
    device = mapping(data.get("device"), "device")
    connection(device)
    config = fields(data.get("deployment"), {"runtime_profile", "project", "root", "public", "data_root",
                                             "networks", "volumes", "files", "commands", "image_prefix"}, "deployment")
    name(config.get("runtime_profile"), "runtime_profile")
    for key in ("networks", "volumes", "public", "files", "commands"):
        mapping(config.get(key, {}), key)
    public, files = bindings(data)
    settings = ordinary({k: v for k, v in config.items() if k not in ("public", "files", "commands")},
                        public, "deployment")
    for key in ("root", "data_root"):
        if key == "data_root" and key not in settings:
            continue
        root = text(settings.get(key), "deployment." + key)
        if (not re.fullmatch("/[A-Za-z0-9_./-]+", root) or root.startswith("//")
                or str(PurePosixPath(root)) != root or ".." in PurePosixPath(root).parts):
            raise DevtoolError(f"expected canonical deployment.{key} below /")
    if "data_root" in settings:
        control, data_dir = PurePosixPath(settings["root"]), PurePosixPath(settings["data_root"])
        if data_dir.is_relative_to(control) or control.is_relative_to(data_dir):
            raise DevtoolError("deployment roots must be separate")
    if not re.fullmatch("[a-z0-9][a-z0-9_-]*", text(settings.get("project"), "deployment.project")):
        raise DevtoolError("invalid deployment.project")
    if "image_prefix" in settings and not re.fullmatch(
            r"[a-z0-9][a-z0-9._:/-]*", text(settings["image_prefix"], "deployment.image_prefix")):
        raise DevtoolError("invalid deployment.image_prefix")
    commands = fields(config.get("commands", {}), ACTIONS | {"load"}, "deployment.commands")
    for action, body in commands.items():
        text(body, action)
    settings["commands"] = commands
    modules, seen, destinations = {}, set(), set()
    for module, task in mapping(data.get("tasks"), "tasks").items():
        name(module, "module")
        row = fields(task, {"dependencies", "services", "requires_files", "files"} | ACTIONS, module)
        if "files" in row:
            if "data_root" not in settings:
                raise DevtoolError(f"{module}: missing deployment.data_root")
            modules[module] = {"files": file_mappings(row, module, public, destinations)}
            continue
        required = [relative(expand(path, public, module), module)
                    for path in strings(row.get("requires_files", []), module + ".requires_files")]
        if module == "all" and required:
            raise DevtoolError("requires_files belongs to a service module")
        actions = {k: text(v, module + "." + k) for k, v in row.items() if k in ACTIONS}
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
        modules[module] = {"dependencies": deps, "services": services, "requires_files": required,
                           "commands": {**commands, **actions}}
    if "all" not in modules or not modules["all"]["dependencies"]:
        raise DevtoolError("missing tasks.all.dependencies")
    return device, settings, modules, files, private_values(device, config.get("files", {}))
