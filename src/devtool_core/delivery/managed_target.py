"""Run selected project commands on the SSH host with a module-scoped Compose file."""
from contextlib import contextmanager, ExitStack
import json
import re
import shlex
import subprocess
import tarfile
import time

from ..model import DevtoolError
from .file_sync import prepare_mounts, require_files, sync_files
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


class OwnershipConflict(DevtoolError):
    def __init__(self, message, name, project):
        super().__init__(message)
        self.name = name
        self.project = project


def instance_commands(run, conflict):
    """Read the conflicting Compose project without executing commands inside it."""
    project = conflict.project
    if not project:
        return {}
    result = run("ls", "-a", "--no-trunc", "--filter", f"label=com.docker.compose.project={project}",
                 "--format", "{{.ID}}")
    ids = result.stdout.splitlines()
    if result.returncode or not ids or not all(re.fullmatch("[0-9a-f]{64}", i) for i in ids):
        return {}
    result = run("inspect", "--format", "{{json .Name}}\t{{json .Config.Labels}}\t{{json .Config.Cmd}}", *ids)
    if result.returncode:
        return {}
    found = {}
    for line in result.stdout.splitlines():
        name, labels, command = map(json.loads, line.split("\t"))
        if (not isinstance(name, str) or not name.startswith("/") or not isinstance(labels, dict)
                or labels.get("com.docker.compose.project") != project
                or not labels.get(OWNER) or labels[OWNER] != labels.get("com.docker.compose.project.working_dir")):
            return {}
        found[name[1:]] = (labels[OWNER], labels.get("com.docker.compose.service"), command)
    return found if len(found) == len(ids) and conflict.name in found else {}


def check_ownership(plan, name, service, labels):
    root = plan.settings["root"]
    project = plan.settings["project"]
    expected = {
        "com.docker.compose.project": ("项目", project),
        "com.docker.compose.service": ("服务", service),
        OWNER: ("归属目录", root),
        "com.docker.compose.project.working_dir": ("工作目录", root),
    }
    missing = [field for key, (field, _) in expected.items() if key not in labels]
    conflicts = [field for key, (field, value) in expected.items() if key in labels and labels[key] != value]
    if not missing and not conflicts:
        return

    # Only display the project label. Other Docker labels may contain arbitrary data.
    actual = labels.get("com.docker.compose.project")
    if not isinstance(actual, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,255}", actual):
        shown = "（缺少标签）" if "com.docker.compose.project" not in labels else "（标签值无效）"
        actual = None
    else:
        shown = redact(actual, plan)
    host = plan.device["host"].rsplit("@", 1)[-1]
    lines = [
        "部署实例与当前配置不匹配",
        f"目标设备    {host}",
        f"预期项目    {project}",
        f"实际项目    {shown}",
        f"冲突容器    {name}",
    ]
    if conflicts:
        lines.append("不匹配项    " + "、".join(conflicts))
    if missing:
        lines.append("缺少标签    " + "、".join(missing))
    raise OwnershipConflict("\n".join(lines), name, actual)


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
                or (labels is not None and not isinstance(labels, dict))):
            raise ValueError
    except (TypeError, ValueError):
        raise DevtoolError(f"无法确认容器 {name} 的归属，Docker 返回的容器标识、状态或标签无效。") from None
    check_ownership(plan, name, service, labels or {})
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
    print("-------- 镜像同步 --------", flush=True)
    sync_images(run.ssh, root, paths)
    for key, tag in tags.items():
        code = invoke(run, plan, command, IMAGE=tag, TAR=f"image/{key}.tar")
        if code:
            print(f"[失败] {key} 加载镜像失败（退出码 {code}）", flush=True)
            return code
    prepare_mounts(run, plan)
    for name, data in plan.files.items():
        publish(run, root, name, data.decode())
    for module in plan.modules:
        services = {k: v for k, v in doc["services"].items() if plan.services[k]["module"] == module}
        publish(run, root, f"compose-{module}.json", json.dumps({**doc, "services": services}))
    return 0


def operate(run, plan, action, image_root=None, target_root=None):
    started = time.monotonic()
    verb = {"install": "安装", "update": "更新", "stop": "停止", "clean": "清理",
            "start": "启动", "restart": "重启"}.get(action)
    targets = {}
    for key, row in plan.services.items():
        if not row["operation"]:
            raise DevtoolError(f"missing {action} command for {row['module']}")
        code, snapshot = inspect(run, plan, key)
        if code:
            print(f"[失败] {key} 查询容器失败（退出码 {code}）", flush=True)
            return code
        state = snapshot[1]
        if action == "install" and state != "missing":
            raise DevtoolError(f"{key}: already exists, use update")
        if state == "missing" and action in {"status", "logs", "stop", "clean"}:
            print(f"[跳过] {key}（容器不存在）", flush=True)
            continue
        if action != "install" and state == "missing":
            raise DevtoolError(f"{key}: not installed")
        if action == "clean" and state not in {"created", "exited"}:
            raise DevtoolError(f"{key} 尚未停止，请先执行 deploy stop 再清理。")
        if action == "update" and row.get("oneshot") and state == "running":
            raise DevtoolError(f"{key}: initialization still running")
        if action == "update" and state not in {"running", "created", "exited"}:
            raise DevtoolError(f"{key}: cannot preserve {state} during update")
        if action in {"restart", "stop"} and state != "running":
            reason = {"exited": "已退出", "created": "尚未启动"}.get(state, state)
            print(f"[跳过] {key}（{reason}）", flush=True)
            continue
        targets[key] = snapshot
    if action in {"install", "update"}:
        if plan.file_tasks:
            print("-------- 配置同步 --------", flush=True)
            sync_files(run, plan, target_root)
            if not plan.services:
                print(f"配置更新完成，耗时 {time.monotonic() - started:.1f} 秒。", flush=True)
                return 0
        require_files(run, plan)
        code = prepare(run, plan, image_root)
        if code:
            return code
        print(f"-------- 服务{verb} --------", flush=True)
    completed = set()
    completed_modules = set()
    for index, (key, snapshot) in enumerate(targets.items()):
        row = plan.services[key]
        dependent_exit = False
        if action not in {"logs", "status"}:
            code, current = inspect(run, plan, key)
            # A completed dependency can disconnect its client. Preserve the original
            # running intent only for the same container in this operation.
            dependent_exit = (
                action in {"update", "restart"} and snapshot[1] == "running"
                and current == (snapshot[0], "exited")
                and (not completed.isdisjoint(row["dependencies"])
                     or not completed_modules.isdisjoint(row["module_dependencies"]))
            )
            if code or (current != snapshot and not dependent_exit):
                raise DevtoolError(f"{key}: container changed before {action}")
        code = invoke(run, plan, row["operation"], ACTION=action, SERVICE=key, STATE=snapshot[1],
                      CONTAINER=row["container"]["container_name"], ONESHOT=int(row.get("oneshot", False)),
                      COMPOSE_FILE=f"compose-{row['module']}.json", COMPOSE_PROJECT_NAME=plan.settings["project"],
                      COMPOSE_IGNORE_ORPHANS=1)
        if code:
            operation = f"依赖服务{verb}后退出，恢复" if dependent_exit else (verb or action)
            print(f"[失败] {key} {operation}失败（退出码 {code}）", flush=True)
            if pending := list(targets)[index+1:]:
                print(f"未执行    {'、'.join(pending)}", flush=True)
            return code
        if action in {"update", "restart"}:
            code, now = inspect(run, plan, key)
            if code or (action == "restart" and now != snapshot) or (
                    now[1] not in ({"running"} if snapshot[1] == "running" else {"created", "exited"})):
                if dependent_exit:
                    if code:
                        reason = f"无法查询容器状态（退出码 {code}）"
                    elif action == "restart" and now[0] != snapshot[0]:
                        reason = "容器 ID 已改变"
                    else:
                        reason = f"容器状态为 {now[1]}"
                    raise DevtoolError(f"{key} 在依赖服务{verb}后退出，恢复失败，{reason}。")
                raise DevtoolError(f"{key}: unexpected state after {action}")
        completed.add(key)
        completed_modules.add(row["module"])
        if verb:
            print(f"[成功] {key}", flush=True)
        else:
            print(f"{key}: {action} OK")
    if verb:
        skipped = len(plan.services) - len(targets)
        print(f"{verb}完成，成功 {len(targets)}，跳过 {skipped}，耗时 {time.monotonic() - started:.1f} 秒。", flush=True)
    return 0
