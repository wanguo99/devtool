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


def claim(value, label, destinations):
    path = PurePosixPath(relative(value, label))
    if any(path.is_relative_to(other) or other.is_relative_to(path) for other in destinations):
        raise DevtoolError(f"{label}: overlapping destination {path}")
    destinations.add(path)
    return value


def file_task(row, module, public, packages, destinations):
    fields(row, {"format", "files", "provides", "links", "default_actions"} | ACTIONS, module)
    commands = {k: text(row.get(k), module + "." + k) for k in ACTIONS}
    defaults = strings(row.get("default_actions", ["install"]), module)
    if set(defaults) - ACTIONS or module == "all":
        raise DevtoolError(f"{module}: invalid default actions or task")
    provides = []
    for item in strings(row.get("provides"), module):
        if not item.endswith("/"):
            raise DevtoolError(f"{module}: provides expects directory paths ending with /")
        provides.append(claim(item[:-1], module, destinations) + "/")
    if not provides or not isinstance(row["files"], list) or not row["files"]:
        raise DevtoolError(f"{module}: missing files or provides")
    fmt = row.get("format", "tar.gz")
    if fmt not in ("tar.gz", "plain"):
        raise DevtoolError(f"{module}: invalid file format")
    files = []
    for pair in row["files"]:
        fields(pair, {"from", "to"}, module)
        src, dst = (expand(pair.get(k), public, module) for k in ("from", "to"))
        files.append((relative(src, module), claim(dst, module, packages)))
        if fmt == "plain" and not dst.startswith(tuple(provides)):
            raise DevtoolError(f"{module}: file outside provides")
    links = {}
    if not isinstance(row.get("links", []), list):
        raise DevtoolError(f"{module}: expected links array")
    for pair in row.get("links", []):
        fields(pair, {"from", "to"}, module)
        src, dst = (relative(expand(pair.get(k), public, module), module) for k in ("from", "to"))
        if not src.startswith(tuple(provides)):
            raise DevtoolError(f"{module}: link source outside provides")
        links[claim(dst, module, destinations)] = src
    return dict(format=fmt, files=files, provides=provides, links=links, commands=commands, default_actions=defaults)


def decode(data):
    fields(data, {"device", "deployment", "tasks", "shared"}, "DEPLOY")
    device = mapping(data.get("device"), "device")
    connection(device)
    config = fields(data.get("deployment"), {"runtime_profile", "project", "root", "public", "data_root",
                                             "networks", "volumes", "files", "commands", "image_prefix", "verify_exports", "agent", "agent_inbox", "agent_only", "agent_enrollment", "agent_observer", "shared", "ensure_image"}, "deployment")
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
    if "verify_exports" in settings and (type(settings["verify_exports"]) is not bool or
            (settings["verify_exports"] and not isinstance(device.get("architecture"), str))):
        raise DevtoolError("verify_exports requires a boolean and a device architecture")
    for field in ("agent", "agent_inbox", "agent_enrollment", "agent_observer"):
        if field in settings:
            path = text(settings[field], field)
            if not re.fullmatch(r"/[A-Za-z0-9_./-]+", path) or ".." in PurePosixPath(path).parts or str(PurePosixPath(path)) != path:
                raise DevtoolError(f"invalid deployment.{field}")
    enrollment = settings.get("agent_enrollment")
    if "agent_observer" in settings and not enrollment:
        raise DevtoolError("observer requires agent enrollment marker")
    if enrollment and (not settings.get("agent") or not re.fullmatch("/etc/[A-Za-z0-9][A-Za-z0-9_.-]*",enrollment)):
        raise DevtoolError("expected a protected enrollment directory under /etc")
    if type(settings.get("agent_only", False)) is not bool or (settings.get("agent_only") and not settings.get("agent")):
        raise DevtoolError("invalid deployment.agent_only")
    if "image_prefix" in settings and not re.fullmatch(
            r"[a-z0-9][a-z0-9._:/-]*", text(settings["image_prefix"], "deployment.image_prefix")):
        raise DevtoolError("invalid deployment.image_prefix")
    commands = fields(config.get("commands", {}), ACTIONS | {"load"}, "deployment.commands")
    for action, body in commands.items():
        text(body, action)
    settings["commands"] = commands
    modules, seen, destinations, packages = {}, set(), set(), set()
    for module, task in mapping(data.get("tasks"), "tasks").items():
        name(module, "module")
        row = mapping(task, module)
        if "files" in row:
            if "data_root" not in settings:
                raise DevtoolError(f"{module}: missing deployment.data_root")
            modules[module] = file_task(row, module, public, packages, destinations)
            continue
        fields(task, {"dependencies", "services", "requires_files"} | ACTIONS, module)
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
    shared = settings.get("shared")
    if "shared" in settings:
        name(shared, "shared module")
        if shared in modules or shared not in mapping(data.get("shared", {}), "shared"):
            raise DevtoolError("expected a distinct shared module from the baseline")
    if type(settings.get("ensure_image", False)) is not bool:
        raise DevtoolError("ensure_image requires a boolean")
    if settings.get("ensure_image"):
        if shared or len(seen) != 1 or len(modules) != 2 or not settings.get("verify_exports"):
            raise DevtoolError("ensure_image requires a single service with verified exports")
    return device, settings, modules, files, private_values(device, config.get("files", {}))


def shared_target(data, decoded):
    """Resolve the shared module on the selected host, without a second SSH identity."""
    from copy import deepcopy
    from ..profile import merge

    device, settings = decoded[:2]
    alias = settings["shared"]
    spec = fields(data["shared"][alias], {"hosts", "base", "variants"}, "shared definition")
    hosts = mapping(spec.get("hosts"), "shared hosts")
    variant = name(hosts.get(device["host"]), "shared host variant")
    variants = mapping(spec.get("variants"), "shared variants")
    body = deepcopy(mapping(spec.get("base"), "shared base"))
    merge(body, mapping(variants.get(variant), "shared variant"))
    fields(body, {"deployment", "tasks"}, "shared project")
    inherited = {k: settings[k] for k in ("commands", "agent", "agent_only", "agent_enrollment",
                 "agent_inbox", "image_prefix", "verify_exports") if k in settings}
    merge(mapping(body.get("deployment"), "shared deployment"), inherited)
    target = decode(dict(body, device=device))
    if not target[1].get("ensure_image") or alias not in target[2]:
        raise DevtoolError("shared module requires a verified single-service project")
    return target
