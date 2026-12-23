"""Run selected project commands on the SSH host with a module-scoped Compose file."""
from contextlib import contextmanager, ExitStack
import json
import re
import shlex
import subprocess
import tarfile
import time

from ..model import DevtoolError
from .file_sync import ensure_directories, prepare_mounts, require_files, sync_files
from ..runtime import external_environment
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
                or not labels.get("com.docker.compose.project.working_dir")):
            return {}
        found[name[1:]] = (labels["com.docker.compose.project.working_dir"], labels.get("com.docker.compose.service"), command)
    return found if len(found) == len(ids) and conflict.name in found else {}


def check_ownership(plan, name, service, labels):
    root = plan.settings["root"]
    project = plan.settings["project"]
    expected = {
        "com.docker.compose.project": ("项目", project),
        "com.docker.compose.service": ("服务", service),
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


def run_command(run, plan, command, **values):
    env = shlex.join([f"{key}={value}" for key, value in values.items()])
    result = run(f"cd {plan.settings['root']} && env {env} /bin/sh -ec {shlex.quote(command)}")
    if result.returncode:
        print(redact(result.stdout + result.stderr, plan), end="")
    return result


def invoke(run, plan, command, **values):
    return run_command(run, plan, command, **values).returncode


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
    paths = {row["image"]: image_root / "docker" / (row["image"] + ".tar") for row in plan.services.values()}
    tags = {key: image_tag(path) for key, path in paths.items()}
    doc = plan.render(tags)
    print("-------- 镜像同步 --------", flush=True)
    sync_images(run.ssh, root, paths)
    print("-------- 镜像加载 --------", flush=True)
    for index, (key, tag) in enumerate(tags.items(), 1):
        started = time.monotonic()
        print(f"[{index}/{len(tags)}] {key} 检查并加载镜像", flush=True)
        result = run_command(run, plan, command, IMAGE=tag, TAR=f"image/{key}.tar")
        if result.returncode:
            print(f"[失败] {key} 加载镜像失败（退出码 {result.returncode}）", flush=True)
            return result.returncode
        # Report only explicit outcomes from the configured command, never its raw output.
        outcome = {"loaded": "已导入", "reused": "复用已有镜像"}.get(result.stdout.strip(), "加载命令完成")
        print(f"[成功] {key} {outcome}，耗时 {time.monotonic() - started:.1f} 秒", flush=True)
    prepare_mounts(run, plan)
    for name, data in plan.files.items():
        publish(run, root, name, data.decode())
    for module in plan.modules:
        services = {k: v for k, v in doc["services"].items() if plan.services[k]["module"] == module}
        publish(run, root, f"compose-{module}.json", json.dumps({**doc, "services": services}))
    return 0


def operate(run, plan, action, image_root=None, *, expected_snapshot=None):
    started = time.monotonic()
    verb = {"install": "安装", "update": "更新", "clean": "清理"}[action]
    targets = {}
    for key, row in plan.services.items():
        if not row["operation"]:
            raise DevtoolError(f"missing {action} command for {row['module']}")
        code, snapshot = inspect(run, plan, key)
        if code:
            print(f"[失败] {key} 查询容器失败（退出码 {code}）", flush=True)
            return code
        if expected_snapshot is not None and snapshot != expected_snapshot:
            raise DevtoolError(f"{key}: shared service changed before {action}")
        state = snapshot[1]
        if action == "install" and state != "missing":
            raise DevtoolError(f"{key}: already exists, use update")
        if action == "update" and state == "missing":
            raise DevtoolError(f"{key}: not installed")
        if action == "update" and row.get("oneshot") and state == "running":
            raise DevtoolError(f"{key}: initialization still running")
        if action == "update" and state not in {"running", "created", "exited"}:
            raise DevtoolError(f"{key}: cannot preserve {state} during update")
        targets[key] = snapshot
    if action == "clean" and targets:
        ensure_directories(run, {plan.settings["root"]})
    if plan.file_tasks:
        print(f"-------- 配置{verb} --------", flush=True)
        code = sync_files(run, plan, image_root, action, invoke)
        if code:
            return code
        if not plan.services:
            print(f"配置{verb}完成，耗时 {time.monotonic() - started:.1f} 秒。", flush=True)
            return 0
    if action != "clean":
        require_files(run, plan)
        code = prepare(run, plan, image_root)
        if code:
            return code
    print(f"-------- 服务{verb} --------", flush=True)
    if action == "update":
        print("镜像复用不跳过服务更新，运行中的服务可能短暂中断。", flush=True)
    completed = set()
    completed_modules = set()
    keys = list(targets)
    for index, (key, snapshot) in enumerate(targets.items()):
        row = plan.services[key]
        code, current = inspect(run, plan, key)
        # Preserve the original running intent if an updated dependency disconnected this client.
        dependent_exit = (
            action == "update" and snapshot[1] == "running"
            and current == (snapshot[0], "exited")
            and (not completed.isdisjoint(row["dependencies"])
                 or not completed_modules.isdisjoint(row["module_dependencies"]))
        )
        same_clean_target = action == "clean" and current and current[0] == snapshot[0]
        if code or (current != snapshot and not dependent_exit and not same_clean_target):
            raise DevtoolError(f"{key}: container changed before {action}")
        extra = {}
        if action == "clean":
            image = ""
            if snapshot[0]:
                result = run("inspect", "--format", "{{.Config.Image}}", snapshot[0])
                image = result.stdout.strip()
                if result.returncode or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9@.:/_-]*", image):
                    raise DevtoolError(f"{key}: cannot identify installed image")
            last = index == len(keys) - 1
            extra = dict(IMAGE=image, IMAGE_KEY=row["image"], TAR=f"image/{row['image']}.tar",
                         LAST_SERVICE=int(last), ALL_SERVICES=int(plan.all_services),
                         LAST_IN_MODULE=int(last or plan.services[keys[index+1]]["module"] != row["module"]))
        operation = verb
        if action == "install":
            operation = "执行初始化" if row.get("oneshot") else "启动服务"
        elif action == "update":
            operation = "更新运行中的服务" if snapshot[1] == "running" else "更新并保持停止"
        print(f"[{index+1}/{len(keys)}] {key} {operation}", flush=True)
        service_start = time.monotonic()
        code = invoke(run, plan, row["operation"], **extra, ACTION=action, SERVICE=key, STATE=snapshot[1],
                      CONTAINER=row["container"]["container_name"], ONESHOT=int(row.get("oneshot", False)),
                      COMPOSE_FILE=f"compose-{row['module']}.json", COMPOSE_PROJECT_NAME=plan.settings["project"],
                      COMPOSE_IGNORE_ORPHANS=1)
        if code:
            operation = f"依赖服务{verb}后退出，恢复" if dependent_exit else verb
            print(f"[失败] {key} {operation}失败（退出码 {code}）", flush=True)
            if pending := list(targets)[index+1:]:
                print(f"未执行    {'、'.join(pending)}", flush=True)
            return code
        outcome = "清理命令完成"
        if action == "install":
            code, now = inspect(run, plan, key)
            if code:
                outcome = "安装命令完成，无法查询容器状态"
            else:
                status = now[1]
                outcome = {"running": "已启动", "created": "仅创建，未启动"}.get(status, "安装命令完成")
                if row.get("oneshot") and status == "exited":
                    outcome = "初始化已执行，容器已退出"
                outcome += f"（{status}）"
        elif action == "update":
            code, now = inspect(run, plan, key)
            expected = {"running"} if snapshot[1] == "running" else {"created", "exited"}
            if code or now[1] not in expected:
                reason = f"无法查询容器状态（退出码 {code}）" if code else f"容器状态为 {now[1]}"
                if dependent_exit:
                    raise DevtoolError(f"{key} 在依赖服务{verb}后退出，恢复失败，{reason}。")
                raise DevtoolError(f"{key}: unexpected state after {action}（{reason}）")
            if now[1] == "running":
                outcome = "已重建并启动" if now[0] != snapshot[0] else "原容器运行中"
            else:
                outcome = "仅重建，保持停止" if now[0] != snapshot[0] else "原容器保持停止"
            outcome += f"（{now[1]}）"
        completed.add(key)
        completed_modules.add(row["module"])
        print(f"[成功] {key} {outcome}，耗时 {time.monotonic() - service_start:.1f} 秒", flush=True)
    print(f"{verb}完成，成功 {len(targets)}，耗时 {time.monotonic() - started:.1f} 秒。", flush=True)
    return 0
