"""Deployment command boundary. A dry run describes scope, never grants activation."""
import json

from ..config.device import decode
from ..delivery.managed_target import operate, transport
from ..model import DevtoolError
from ..planning.device import ACTIVATION, plan


def authorize(action, required, grants, *, test_only=None, offline_only=None, allow_test_only=False):
    if set(required) - set(grants):
        raise DevtoolError("missing explicit operation grant")
    if action in ACTIVATION:
        if type(test_only) is not bool or type(offline_only) is not bool:
            raise DevtoolError("cannot verify activation restrictions")
        if offline_only or test_only and not allow_test_only:
            raise DevtoolError("activation restricted")


def run_deploy(args, config, image_root):
    deployment = plan(decode(config.data), args.action, args.task)
    required = deployment.settings.get("required", {}).get(args.action, [])
    if args.action == "restart":
        start = deployment.settings.get("required", {}).get("start", [])
        required = list(dict.fromkeys([*start, *required]))
    if args.dry_run:
        services = deployment.services
        print(json.dumps(dict(mode="offline-plan", action=args.action, project=deployment.document["name"],
                              config=config.name, image_root=str(image_root.relative_to(config.root)) if image_root else None,
                              modules=deployment.modules, services=list(services),
                              images=list(dict.fromkeys(row["image"] for row in services.values())),
                              required=required, image_checked=False, target_checked=False,
                              activation_allowed=False)))
        return 0
    # Restart checks the installed policy during target inspection.
    authorize(args.action, required, args.grant, allow_test_only=args.allow_test_only)
    if args.action == "restart" and deployment.settings.get("offline_only"):
        raise DevtoolError("offline-only deployment cannot restart")
    with transport(deployment.device) as run:
        return operate(run, deployment, args.action, allow_test_only=args.allow_test_only)
