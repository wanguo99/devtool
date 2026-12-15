"""Address only owned containers by immutable ID. Never invoke a project-wide action."""
from contextlib import contextmanager, ExitStack
import json
import re
import shlex
import subprocess

from ..model import DevtoolError
from ..runtime import external_environment
from ..runtime.compose import OWNER, RESTRICTION
from ..runtime.ssh_session import (device_known_hosts, host_key_options, password_session,
                                   session_options, valid_host)


@contextmanager
def transport(device):
    host = valid_host(device.get("host") if isinstance(device.get("host"), str) else "")
    port = device.get("port", 22)
    key = device.get("host_key")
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
    return 0, (identity, status, labels.get(RESTRICTION))


def redact(output, plan):
    secrets = plan.private_values
    for secret in sorted(secrets, key=len, reverse=True):
        output = output.replace(secret, "[redacted]")
    return output


def operate(run, plan, action, *, allow_test_only=False):
    if action not in {"status", "logs", "stop", "clean", "restart"}:
        raise DevtoolError("activation unavailable")
    targets = {}
    for key in plan.services:
        code, snapshot = inspect(run, plan, key)
        if code:
            print(f"{key}: inspect failed ({code})")
            return code
        if action == "restart":
            _, status, policy = snapshot
            if status != "running":
                print(f"{key}: skipped ({status})")
                continue
            if policy == "test" and not allow_test_only:
                raise DevtoolError(f"{key}: restart requires --allow-test-only")
            if policy not in ("normal", "test"):
                raise DevtoolError(f"{key}: offline or unknown restart restriction")
        targets[key] = snapshot
        if action == "clean" and snapshot[1] not in {"created", "exited"}:
            raise DevtoolError(f"stop {key} before cleaning")
    for key, (identity, status, _) in targets.items():
        if action == "status":
            print(f"{key}: {status}")
            continue
        if action == "stop" and status in {"created", "exited"}:
            continue
        if action == "restart":
            code, current = inspect(run, plan, key)
            if code:
                print(f"{key}: inspect failed ({code})")
                return code
            if current != targets[key]:
                raise DevtoolError(f"{key}: container changed before restart")
            command = plan.services[key]["restart_argv"]
        else:
            command = {"logs": ("logs", "--tail", "100"), "stop": ("stop",), "clean": ("rm",)}[action]
        result = run(*command, identity)
        if result.returncode:
            print(f"{key}: {action} failed ({result.returncode})")
            return result.returncode
        if action == "restart":
            code, current = inspect(run, plan, key)
            if code or current != targets[key]:
                raise DevtoolError(f"{key}: could not confirm the same container is running after restart")
            print(f"{key}: restarted")
        if action == "logs":
            print(f"[{key}]")
            print(redact(result.stdout + result.stderr, plan), end="")
    return 0
