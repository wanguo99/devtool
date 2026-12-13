"""Decode project-owned device contracts without opening a device during builds."""
from __future__ import annotations

import base64
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tomllib

from ..model import DevtoolError, Target, identifier, strings
from ..planning.device import validate_references
from .schema import fields, mapping

LIMIT = 128 * 1024
SERVICE = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]*")


def read_device(path: Path):
    """Accept ordinary checkout modes without changing the caller’s file."""
    path = Path(os.path.abspath(path))
    if path.resolve() != path or path.suffix != ".toml":
        raise DevtoolError("device must be a direct TOML file")
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o002
                    or not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT):
                raise ValueError
            raw = stream.read(LIMIT + 1)
            if len(raw) > LIMIT:
                raise ValueError
            data = tomllib.loads(raw.decode())
        if set(data) != {"device", "profiles"} or not isinstance(data["device"], dict):
            raise ValueError
        device, profiles = data["device"], data["profiles"]
        if not profiles or not isinstance(profiles, dict) or any(
                not SERVICE.fullmatch(key) or not isinstance(row, dict) for key, row in profiles.items()):
            raise ValueError
        if not isinstance(device.get("host"), str) or not re.fullmatch(
                r"[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9_.-]*", device["host"]):
            raise ValueError
        port = device.get("port", 22)
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError
        if "host_key" in device:
            key = device["host_key"]
            if not isinstance(key, str) or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", key):
                raise ValueError
            if not base64.b64decode(key.split()[1], validate=True).startswith(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"):
                raise ValueError
        if "password" in device:
            value = device["password"]
            if not isinstance(value, str) or not value or len(value.encode()) > 4096 or any(c in value for c in "\r\n\0"):
                raise ValueError
        return device, profiles
    except (OSError, ValueError, RecursionError):
        # Never quote parse errors, offending input, or secret values.
        raise DevtoolError("invalid device configuration (expected an owned, regular TOML file, not world-writable)") from None


def contract(data):
    if "device" not in data:
        if "firmware" in data:
            raise DevtoolError("firmware requires managed device tasks")
        return None, {}
    firmware = data.get("firmware")
    allowed = {"root", "project", "public", "files", "required", "networks", "volumes"}
    if firmware is None:
        allowed.add("profile")
    else:
        fields(firmware, {"topology", "runtime_contract", "platform", "architecture", "members"}, "firmware")
        identifier(firmware.get("runtime_contract"), "firmware runtime contract")
    config = fields(data["device"], allowed, "device")
    if firmware is not None:
        config["profile"] = identifier(firmware.get("topology"), "firmware topology")
    identifier(config.get("profile"), "device profile")
    project = config.get("project")
    if not isinstance(project, str) or not re.fullmatch("[a-z0-9][a-z0-9_-]*", project):
        raise DevtoolError("invalid managed project")
    root = config.get("root")
    if (not isinstance(root, str) or not re.fullmatch(r"/[A-Za-z0-9_./-]+", root)
            or str(PurePosixPath(root)) != root or ".." in PurePosixPath(root).parts or root.startswith("//")):
        raise DevtoolError("device.root must be a canonical absolute directory below /")
    for key in ("networks", "volumes", "files", "required"):
        mapping(config.get(key, {}), "device." + key)
    for op, grants in config.get("required", {}).items():
        identifier(op, "operation")
        for grant in strings(grants, "required grants"):
            identifier(grant, "grant")
    tasks, targets, services = {}, {}, {}
    for key, item in mapping(data.get("tasks", {}), "tasks").items():
        if not key.startswith("deploy.") or key == "deploy.all":
            continue
        fields(item, {"commands", "dependencies", "container", "check", "description", "image_key", "oneshot"}, key)
        service = identifier(key[7:], "device service")
        item["target"] = "device." + service
        row = {"container": mapping(item.pop("container", {}), "container"), "commands": item.get("commands")}
        if set(row["container"]) & {"image", "command", "build"}:
            raise DevtoolError("managed images and commands are bound separately")
        commands = row["commands"]
        if not isinstance(commands, list) or len(commands) != 1 or not strings(commands[0], key):
            raise DevtoolError("managed tasks need exactly one argv array")
        if "oneshot" in item:
            if item.pop("oneshot") is not True:
                raise DevtoolError("oneshot must be true when specified")
            row.update(oneshot=True, image_key=identifier(item.pop("image_key", None), "image key"))
        elif firmware is not None:
            services[service] = identifier(item.pop("image_key", None), "image key")
        if "check" in item:
            row["check"] = list(strings(item.pop("check"), key + ".check"))
            if not row["check"]:
                raise DevtoolError("empty managed check")
        if "dependencies" in item:
            deps = strings(item["dependencies"], key + ".dependencies")
            if any(not name.startswith("deploy.") for name in deps):
                raise DevtoolError("device dependencies must be managed tasks")
            row["dependencies"] = [name[7:] for name in deps]
        tasks[service] = row
        targets[item["target"]] = Target(item["target"], "managed", root)
    if not tasks or any(set(row.get("dependencies", [])) - tasks.keys() for row in tasks.values()):
        raise DevtoolError("missing managed deployment tasks")
    if firmware is not None:
        if not services or any(t.get("oneshot") and t["image_key"] not in services.values() for t in tasks.values()):
            raise DevtoolError("one-shot tasks must reference a regular service image")
        firmware["services"] = services
        for task in tasks.values():
            for argv in [*task["commands"], task.get("check", [])]:
                for index, arg in enumerate(argv):
                    argv[index] = arg.replace("{{firmware.topology}}", config["profile"])
    declaration = {"schema": 1, **config, "tasks": tasks}
    validate_references(declaration)
    return declaration, targets
