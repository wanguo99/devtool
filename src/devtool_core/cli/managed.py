"""Deployment command boundary. A dry run only describes scope."""
import json

from ..config.device import decode
from ..delivery.managed_target import operate, transport
from ..planning.device import plan
from ..model import DevtoolError


def directory(output, name):
    path = output / name
    if path.resolve() != path or not path.is_dir():
        raise DevtoolError(f"missing or unsafe {name} directory: {path}")
    return path


def run_deploy(args, config, output):
    deployment = plan(decode(config.data), args.action, args.task)
    image_root = directory(output, "image") if output and deployment.services else None
    target_root = directory(output, "target") if deployment.file_tasks else None
    if args.dry_run:
        services = deployment.services
        print(json.dumps(dict(mode="offline-plan", action=args.action, project=deployment.document["name"],
                              config=config.name, image_root=str(image_root.relative_to(config.root)) if image_root else None,
                              target_root=str(target_root.relative_to(config.root)) if target_root else None,
                              file_tasks=list(deployment.file_tasks), requires_files=deployment.requires_files,
                              modules=deployment.modules, services=list(services),
                              images=list(dict.fromkeys(row["image"] for row in services.values())),
                              image_checked=False, target_checked=False)))
        return 0
    with transport(deployment.device) as run:
        return operate(run, deployment, args.action, image_root, target_root)
