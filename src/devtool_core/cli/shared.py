"""Reconcile a verified single-service export without changing its project identity."""
from contextlib import nullcontext
from dataclasses import replace
from pathlib import PurePosixPath
import re
import shlex

from ..artifacts.docker import verify_selection
from ..model import DevtoolError
from ..planning.device import plan
from ..config.device import shared_target
from ..delivery.agent import guard_direct
from ..delivery.managed_target import inspect, operate, transport


def current(run, deployment):
    key, = deployment.services
    code, snapshot = inspect(run, deployment, key)
    if code:
        raise DevtoolError(f"{key}: cannot inspect shared service")
    identity, state = snapshot
    if not identity:
        return snapshot, None
    image = run("inspect", "--format", "{{.Image}}", identity)
    if image.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}", image.stdout.strip()):
        raise DevtoolError(f"{key}: cannot identify installed image")
    if inspect(run, deployment, key) != (0, snapshot):
        raise DevtoolError(f"{key}: shared service changed during inspection")
    return (identity, state), image.stdout.strip()


def missing_binds(run, deployment):
    missing = set()
    for volume in deployment.document.get("volumes", {}).values():
        opts = volume.get("driver_opts") or {}
        if not isinstance(opts, dict):
            raise DevtoolError("invalid volume options")
        if not {"bind", "rbind"}.intersection(str(opts.get("o", "")).split(",")):
            continue
        source = opts.get("device")
        if not isinstance(source, str) or not source.startswith("/") or ".." in source.split("/"):
            raise DevtoolError("expected absolute shared bind directory")
        path = shlex.quote(source)
        result = run(f"if test -d {path}; then exit 0; fi; "
                     f"if test -e {path} || test -L {path}; then exit 2; fi; exit 1")
        if result.returncode == 1:
            missing.add(PurePosixPath(source))
        elif result.returncode:
            raise DevtoolError("cannot verify shared bind directory")
    return missing


def prepare_binds(run, deployment, parent=None, image_root=None):
    missing = missing_binds(run, deployment)
    if not missing:
        return 0
    if not parent or not parent.settings.get("data_root"):
        raise DevtoolError("missing shared bind directory")
    root = PurePosixPath(parent.settings["data_root"])
    tasks = {key: row for key, row in parent.file_tasks.items()
             if any(root / prefix in missing for prefix in row["provides"])}
    if missing - {root / prefix for row in tasks.values() for prefix in row["provides"]}:
        raise DevtoolError("missing shared bind directory without selected provider")
    for key in parent.services:
        if inspect(run, parent, key) != (0, (None, "missing")):
            raise DevtoolError("cannot prepare shared mounts for an existing project")
    guard_direct(run, parent.settings, parent.document["services"])
    code = operate(run, replace(parent, services={}, file_tasks=tasks), "install", image_root)
    if code:
        return code
    if missing_binds(run, deployment):
        raise DevtoolError("shared bind directory missing after file installation")
    parent.file_tasks = {k:v for k,v in parent.file_tasks.items() if k not in tasks}
    return 0


def ensure(decoded, image_root, *, connection=None, parent=None):
    deployment = plan(decoded, "install")
    key, = deployment.services
    identities = verify_selection(image_root, deployment)
    expected = identities[deployment.services[key]["image"]]
    session = transport(deployment.device) if connection is None else nullcontext(connection)
    with session as run:
        snapshot, installed = current(run, deployment)
        if installed == expected:
            print(f"{key}: 镜像一致，跳过部署（{snapshot[1]}，{expected}）", flush=True)
            return 0
        action = "install" if installed is None else "update"
        print(f"{key}: {installed or '未安装'} -> {expected} ({action})", flush=True)
        if deployment.settings.get("agent_only"):
            raise DevtoolError(f"{key}: separate agent approval required")
        guard_direct(run, deployment.settings, deployment.document["services"])
        selected = plan(decoded, action)
        code = prepare_binds(run, selected, parent, image_root)
        if code:
            return code
        guard_direct(run, deployment.settings, deployment.document["services"])
        code = operate(run, selected, action, image_root, expected_snapshot=snapshot)
        if code:
            return code
        if current(run, selected)[1] != expected:
            raise DevtoolError(f"{key}: installed image does not match verified export")
        return 0


def shared_config(config, decoded):
    target = shared_target(config.data, decoded)
    if any(decoded[1].get(k) == target[1].get(k) for k in ("project", "root", "data_root") if k in target[1]):
        raise DevtoolError("shared service requires separate project directories")
    if set(instance_names(decoded)) & set(instance_names(target)):
        raise DevtoolError("shared service container name collision")
    return target


def instance_names(decoded):
    return [row["container"]["container_name"] for row in plan(decoded, "ps").services.values()]
