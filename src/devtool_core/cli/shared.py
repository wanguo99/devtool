"""Reconcile a verified single-service export without changing its project identity."""
import re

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


def ensure(decoded, image_root):
    deployment = plan(decoded, "install")
    key, = deployment.services
    identities = verify_selection(image_root, deployment)
    expected = identities[deployment.services[key]["image"]]
    with transport(deployment.device) as run:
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
