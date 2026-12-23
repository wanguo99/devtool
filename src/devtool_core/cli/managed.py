"""Deployment command boundary. A dry run only describes scope."""
import json

from ..config.device import decode
from ..config.loader import load
from ..delivery.agent import guard_direct, route
from .shared import current, ensure, prepare_binds, instance_names, shared_config
from ..delivery.managed_target import OwnershipConflict, instance_commands, operate, transport
from ..planning.device import module_order, plan
from ..runtime.docker import DOCKER_ACTIONS, IMAGE_ACTIONS, DockerExecutor
from ..model import DevtoolError


def directory(output, name):
    path = output / name
    if path.resolve() != path or not path.is_dir():
        raise DevtoolError(f"missing or unsafe {name} directory: {path}")
    return path


def supports(decoded, *commands):
    return all(set(commands) <= row["commands"].keys() for row in decoded[2].values() if row.get("services"))


def matching_configs(config, entries, project, actual):
    """Only suggest local entries matching the same device and the entire observed service set."""
    device = config.data["device"]
    for name, path in entries.items():
        try:
            candidate = load(config.root, path)
            decoded = decode(candidate.data)
            target, settings = decoded[:2]
            if (settings["project"] != project or target["host"] != device["host"]
                    or target.get("port", 22) != device.get("port", 22)):
                continue
            services = plan(decoded, "ps").services
        except (OSError, DevtoolError):
            continue
        expected = {row["container"]["container_name"]: (settings["root"], key, [row["command"]])
                    for key, row in services.items()}
        if actual == expected:
            yield name


def conflict_hint(run, conflict, config, entries, decoded, output):
    lines = [str(conflict), f"当前配置    {config.name}"]
    try:
        actual = instance_commands(run, conflict)
        matches = list(matching_configs(config, entries, conflict.project, actual)) if actual else []
    except (OSError, ValueError, TypeError):
        matches = []
    if len(matches) != 1 or matches[0] == config.name:
        lines.append("无法唯一匹配现场配置，请核对部署场景和容器归属后再操作。")
        return "\n".join(lines)
    current = matches[0]
    lines.extend([f"现场匹配    {current}", f"核对现场    ./devtool deploy ps -a --deploy-profile {current}"])
    if "load" in decoded[1]["commands"] and supports(decoded, "install"):
        build = f" --build-profile {output.name}" if output else ""
        lines.extend([
            "确认允许停服并已准备好新场景的构建产物后，可执行以下命令切换整套服务",
            f"./devtool deploy stop --deploy-profile {current} &&",
            f"./devtool deploy rm --deploy-profile {current} &&",
            f"./devtool deploy install --deploy-profile {config.name}{build}",
        ])
    return "\n".join(lines)


def run_images(args, config, decoded):
    device, settings, modules = decoded[:3]
    if args.action == "rmi":
        targets = args.images
    elif args.task in modules:
        if "files" in modules[args.task]:
            raise DevtoolError(f"{args.task}: file tasks have no images")
        selected = module_order(modules) if args.task == "all" else [args.task]
        prefix = settings.get("image_prefix", "")
        targets = list(dict.fromkeys(prefix + row["image"] for name in selected
                                     for row in modules[name]["services"].values()))
    else:
        targets = [] if args.task is None else [args.task]
    docker = DockerExecutor(args.action, args.native_args, targets)
    if args.dry_run:
        print(json.dumps(dict(mode="offline-plan", action=args.action, config=config.name,
                              commands=docker.commands, target_checked=False)))
        return 0
    with transport(device) as run:
        if args.action == "rmi":
            guard_direct(run, settings, {}, remove_image=True)
        return docker.run(run.ssh)


def run_deploy(args, config, output, entries):
    decoded = decode(config.data)
    if args.action == "agent":
        from ..delivery.agent import invoke
        return invoke(args, decoded[0], decoded[1])
    shared = decoded[1].get("shared")
    prerequisite = None
    if shared and getattr(args, "task", None) == shared:
        if args.action not in ("install", "update", "start", "ps", "logs", "images"):
            raise DevtoolError("unsupported shared service operation")
        decoded = shared_config(config, decoded)
    elif shared and args.action in ("install", "update") and args.task in (None, "all"):
        prerequisite = shared_config(config, decoded)
    if decoded[1].get("agent_only") and args.action in IMAGE_ACTIONS:
        raise DevtoolError("direct deployment disabled for this profile, use deploy agent")
    if args.action in IMAGE_ACTIONS:
        return run_images(args, config, decoded)
    deployment = plan(decoded, args.action, args.task)
    image_root = directory(output, "image") if output else None
    docker = None
    if args.action in DOCKER_ACTIONS:
        docker = DockerExecutor.containers(deployment, args.action, args.native_args,
                                           since_start=args.action == "logs" and args.since_start)
    if args.dry_run:
        services = deployment.services
        extra = {"commands": docker.commands} if docker else {}
        if args.action in ("install", "update") and (prerequisite or decoded[1].get("ensure_image")):
            target = prerequisite or decoded
            extra["ensure_image"] = dict(config=config.name, project=target[1]["project"],
                                         containers=instance_names(target))
        print(json.dumps(dict(mode="offline-plan", action=args.action, project=deployment.document["name"],
                              config=config.name, image_root=str(image_root.relative_to(config.root)) if image_root else None,
                              packages={k: v["files"] for k, v in deployment.file_tasks.items()},
                              links={k: v["links"] for k, v in deployment.file_tasks.items()},
                              file_tasks=list(deployment.file_tasks), requires_files=deployment.requires_files,
                              modules=deployment.modules, services=list(services),
                              images=list(dict.fromkeys(row["image"] for row in services.values())),
                              image_checked=False, target_checked=False, **extra)))
        return 0
    # An approved request belongs only to the original agent target and receipt.
    approved = getattr(args, "request", None) or getattr(args, "approval", None)
    if args.action in ("install", "update") and decoded[1].get("ensure_image") and not approved:
        return ensure(decoded, image_root)
    routed = route(args, deployment)
    if routed is not None:
        return routed
    if image_root and deployment.settings.get("verify_exports"):
        from ..artifacts.docker import verify_selection
        verify_selection(image_root, deployment)
    if not docker:
        print(f"======== deploy-{args.action} ========", flush=True)
        if output:
            print(f"构建配置    {output.name}", flush=True)
        print(f"部署配置    {config.name}", flush=True)
        print(f"目标设备    {deployment.device['host'].rsplit('@', 1)[-1]}", flush=True)
        print(f"部署项目    {deployment.settings['project']}", flush=True)
        scope = [*deployment.file_tasks, *deployment.services]
        print(f"操作范围    {'、'.join(scope)}", flush=True)
    with transport(deployment.device) as run:
        if args.action not in ("ps", "logs"):
            guard_direct(run, deployment.settings, deployment.document["services"],
                         file_scope=deployment.file_scope)
        if docker:
            if args.action == "start" and deployment.settings.get("ensure_image"):
                if current(run, deployment)[1] is None:
                    raise DevtoolError("shared service not installed")
                prepare_binds(run, deployment)
            return docker.run(run.ssh)
        if prerequisite:
            code = ensure(prerequisite, image_root, connection=run,
                          parent=deployment if args.action == "install" else None)
            if code:
                return code
            guard_direct(run, deployment.settings, deployment.document["services"],
                         file_scope=deployment.file_scope)
        try:
            return operate(run, deployment, args.action, image_root)
        except OwnershipConflict as conflict:
            raise DevtoolError(conflict_hint(run, conflict, config, entries, decoded, output)) from None
