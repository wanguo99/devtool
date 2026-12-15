"""Deployment command boundary. A dry run only describes scope."""
import json

from ..config.device import decode
from ..delivery.managed_target import operate, transport
from ..planning.device import plan


def run_deploy(args, config, image_root):
    deployment = plan(decode(config.data), args.action, args.task)
    if args.dry_run:
        services = deployment.services
        print(json.dumps(dict(mode="offline-plan", action=args.action, project=deployment.document["name"],
                              config=config.name, image_root=str(image_root.relative_to(config.root)) if image_root else None,
                              modules=deployment.modules, services=list(services),
                              images=list(dict.fromkeys(row["image"] for row in services.values())),
                              image_checked=False, target_checked=False)))
        return 0
    with transport(deployment.device) as run:
        return operate(run, deployment, args.action, image_root)
