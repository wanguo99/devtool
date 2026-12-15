"""Run selected project commands on the SSH host with a module-scoped Compose file."""
from contextlib import contextmanager, ExitStack
import json
import re
import shlex
import subprocess
import tarfile

from ..model import DevtoolError
from ..runtime import external_environment
from ..runtime.compose import OWNER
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

        def run(*args, data=None):
            command = args[0] if len(args) == 1 else shlex.join(["docker", "container", *args])
            return subprocess.run([*ssh, command], input=data, stdin=subprocess.DEVNULL if data is None else None,
                                  capture_output=True, text=True, errors="replace", env=external_environment())

        run.ssh = ssh
        yield run


def inspect(run, plan, service):
    name = plan.document["services"][service]["container_name"]
    result = run("inspect", "--format", "{{json .Id}} {{json .Name}} {{json .State.Status}} {{json .Config.Labels}}", name)
    if result.returncode:
        if "No such container" in result.stderr or "No such object" in result.stderr:
            return 0, (None, "missing")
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
    secrets = plan.private_values
    for secret in sorted(secrets, key=len, reverse=True):
        output = output.replace(secret, "[redacted]")
    return output


def image_tag(path):
    """Use the tag from docker save, independent of release metadata."""
    if path.is_symlink() or not path.is_file():
        raise DevtoolError(f"missing image archive {path.name}")
    try:
        with tarfile.open(path, "r:") as archive:
            manifest = archive.getmember("manifest.json")
            if not manifest.isfile() or manifest.size > 1048576:
                raise ValueError
            row, = json.load(archive.extractfile(manifest))
            tag, = row["RepoTags"]
            if not re.fullmatch(r"[a-z0-9][A-Za-z0-9./_:-]*", tag):
                raise ValueError
            return tag
    except (tarfile.TarError, KeyError, TypeError, ValueError):
        raise DevtoolError(f"expected a single tagged docker image in {path.name}") from None


def invoke(run, plan, command, **values):
    env = shlex.join([f"{key}={value}" for key, value in values.items()])
    result = run(f"cd {plan.settings['root']} && env {env} /bin/sh -ec {shlex.quote(command)}")
    if result.returncode or "SERVICE" in values and values.get("ACTION") in {"logs", "status"}:
        print(redact(result.stdout + result.stderr, plan), end="")
    return result.returncode


def publish(run, root, path, content):
    # Generated names only. Keep credentials off argv and out of the image directory.
    result = run(f"set -e; umask 077; cd {root}; mkdir -p secrets; "
                 f'tmp=$(mktemp); trap \'rm -f "$tmp"\' EXIT; cat > "$tmp"; mv -f "$tmp" {path}', data=content)
    if result.returncode:
        raise DevtoolError(f"cannot publish {path} ({result.returncode})")


def prepare(run, plan, image_root):
    from .tar_sync import sync_images
    root = plan.settings["root"]
    command = plan.settings["commands"].get("load")
    if not command:
        raise DevtoolError("missing deployment.commands.load")
    paths = {row["image"]: image_root / (row["image"] + ".tar") for row in plan.services.values()}
    tags = {key: image_tag(path) for key, path in paths.items()}
    doc = plan.render(tags)
    sync_images(run.ssh, root, paths)
    for key, tag in tags.items():
        code = invoke(run, plan, command, IMAGE=tag, TAR=f"image/{key}.tar")
        if code:
            print(f"{key}: load failed ({code})")
            return code
    # Compose would create these bind roots as root. Preserve the SSH operator's
    # ownership so files created with the parent UID remain editable.
    directories = sorted({"/".join(v.split(":")[0].split("/")[:3])
                          for service in doc["services"].values() for v in service.get("volumes", [])
                          if isinstance(v, str) and v.startswith("./data/")})
    if directories:
        code = run(f"cd {root} && umask 077 && mkdir -p {shlex.join(directories)}").returncode
        if code:
            raise DevtoolError(f"cannot prepare bind directories ({code})")
    for name, data in plan.files.items():
        publish(run, root, name, data.decode())
    for module in plan.modules:
        services = {k: v for k, v in doc["services"].items() if plan.services[k]["module"] == module}
        publish(run, root, f"compose-{module}.json", json.dumps({**doc, "services": services}))
    return 0


def operate(run, plan, action, image_root=None):
    targets = {}
    for key, row in plan.services.items():
        if not row["operation"]:
            raise DevtoolError(f"missing {action} command for {row['module']}")
        code, snapshot = inspect(run, plan, key)
        if code:
            print(f"{key}: inspect failed ({code})")
            return code
        state = snapshot[1]
        if action == "install" and state != "missing":
            raise DevtoolError(f"{key}: already exists, use update")
        if state == "missing" and action in {"status", "logs", "stop", "clean"}:
            print(f"{key}: missing")
            continue
        if action != "install" and state == "missing":
            raise DevtoolError(f"{key}: not installed")
        if action == "clean" and state not in {"created", "exited"}:
            raise DevtoolError(f"stop {key} before cleaning")
        if action == "update" and row.get("oneshot") and state == "running":
            raise DevtoolError(f"{key}: initialization still running")
        if action == "update" and state not in {"running", "created", "exited"}:
            raise DevtoolError(f"{key}: cannot preserve {state} during update")
        if action in {"restart", "stop"} and state != "running":
            print(f"{key}: skipped ({state})")
            continue
        targets[key] = snapshot
    if action in {"install", "update"}:
        code = prepare(run, plan, image_root)
        if code:
            return code
    for index, (key, snapshot) in enumerate(targets.items()):
        row = plan.services[key]
        if action not in {"logs", "status"}:
            code, current = inspect(run, plan, key)
            # Updating a dependency may disconnect a running client. Keep its
            # original start intent only for the same, still-owned container.
            dependent_exit = (
                action == "update" and snapshot[1] == "running"
                and current == (snapshot[0], "exited")
                and (row["dependencies"] or set(row["module_dependencies"]).intersection(plan.modules))
            )
            if code or (current != snapshot and not dependent_exit):
                raise DevtoolError(f"{key}: container changed before {action}")
        code = invoke(run, plan, row["operation"], ACTION=action, SERVICE=key, STATE=snapshot[1],
                      CONTAINER=row["container"]["container_name"], ONESHOT=int(row.get("oneshot", False)),
                      COMPOSE_FILE=f"compose-{row['module']}.json", COMPOSE_PROJECT_NAME=plan.settings["project"],
                      COMPOSE_IGNORE_ORPHANS=1)
        if code:
            print(f"{key}: {action} failed ({code}), not executed: {', '.join(list(targets)[index+1:]) or '-'}")
            return code
        if action in {"update", "restart"}:
            code, now = inspect(run, plan, key)
            if code or (action == "restart" and now != snapshot) or (
                    now[1] not in ({"running"} if snapshot[1] == "running" else {"created", "exited"})):
                raise DevtoolError(f"{key}: unexpected state after {action}")
        print(f"{key}: {action} OK")
    return 0
