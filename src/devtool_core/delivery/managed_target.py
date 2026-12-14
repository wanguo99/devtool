"""Address only owned containers by immutable ID. Never invoke a project-wide action."""
import base64
from contextlib import contextmanager, ExitStack
import json
import re
import shlex
import subprocess

from ..model import DevtoolError
from ..runtime import external_environment
from ..runtime.compose import OWNER
from ..runtime.device_fields import private_values
from ..runtime.ssh_session import (device_known_hosts, host_key_options, password_session,
                                   session_options, valid_host)


@contextmanager
def transport(device):
    host = valid_host(device.get("host") if isinstance(device.get("host"), str) else "")
    port = device.get("port", 22)
    key = device.get("host_key")
    if type(port) is not int or not 1 <= port <= 65535:
        raise DevtoolError("invalid device port")
    if key is not None and (not isinstance(key, str) or not re.fullmatch("ssh-ed25519 [A-Za-z0-9+/]{68}", key)
                            or not base64.b64decode(key.split()[1]).startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20")):
        raise DevtoolError("invalid device host key")
    with ExitStack() as stack:
        known = stack.enter_context(device_known_hosts(host, port, key))
        if "password" in device:
            if not isinstance(device["password"], str):
                raise DevtoolError("invalid password")
            stack.enter_context(password_session(host, device["password"], port=port, known_hosts=known))
        ssh = ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "ConnectTimeout=10", *host_key_options(known), *session_options(host, port=port),
               "-p", str(port), "--", host]

        def run(*args):
            command = shlex.join(["docker", "--host", "unix:///var/run/docker.sock", "container", *args])
            return subprocess.run([*ssh, command], stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, errors="replace", env=external_environment())

        yield run


def inspect(run, plan, service):
    name = plan.document["services"][service]["container_name"]
    result = run("inspect", "--format", "{{json .Id}} {{json .Name}} {{json .State.Status}} {{json .Config.Labels}}", name)
    if result.returncode:
        return result.returncode, None
    try:
        identity, actual, status, labels = map(json.loads, result.stdout.strip().split(" ", 3))
        if (not isinstance(identity, str) or not re.fullmatch("[a-f0-9]{64}", identity) or actual != "/" + name
                or not isinstance(status, str) or not re.fullmatch("[a-z]+", status)
                or not isinstance(labels, dict) or labels.get(OWNER) != plan.settings["root"]
                or labels.get("com.docker.compose.project") != plan.settings["project"]
                or labels.get("com.docker.compose.service") != service
                or labels.get("com.docker.compose.project.working_dir") != plan.settings["root"]):
            raise ValueError
    except (TypeError, ValueError):
        raise DevtoolError(f"cannot confirm instance ownership for {service}") from None
    return 0, (identity, status)


def redact(output, plan):
    secrets = private_values(plan.device, plan.settings["files"])
    for secret in sorted(secrets, key=len, reverse=True):
        output = output.replace(secret, "[redacted]")
    return output


def operate(run, plan, action):
    if action not in {"status", "logs", "stop", "clean"}:
        raise DevtoolError("activation unavailable")
    targets = {}
    for key in plan.services:
        code, snapshot = inspect(run, plan, key)
        if code:
            print(f"{key}: inspect failed ({code})")
            return code
        targets[key] = snapshot
        if action == "clean" and snapshot[1] not in {"created", "exited"}:
            raise DevtoolError(f"stop {key} before cleaning")
    for key, (identity, status) in targets.items():
        if action == "status":
            print(f"{key}: {status}")
            continue
        if action == "stop" and status in {"created", "exited"}:
            continue
        command = {"logs": ("logs", "--tail", "100"), "stop": ("stop",), "clean": ("rm",)}[action]
        result = run(*command, identity)
        if result.returncode:
            print(f"{key}: {action} failed ({result.returncode})")
            return result.returncode
        if action == "logs":
            print(f"[{key}]")
            print(redact(result.stdout + result.stderr, plan), end="")
    return 0
