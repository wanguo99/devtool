"""Device operations are resolved before authentication or task forwarding."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..config import CONFIG, find_config, project_root, read_project
from ..config.defaults import DEVICE, PROFILE, snapshot, target
from ..config.device import read_device
from ..model import DevtoolError
from ..planning.device import bind
from .arguments import command_index, project_arguments


DELIVERY = {"deploy", "update"}
LEDGER = {"start", "stop", "status", "rollback", "logs", "clean", "clean-cache", "clean-images",
          "restore-retired", "recover", "cancel-transfer"}


def dispatch(argv, profile, device_path):
    """Return a managed exit status or pass the ordinary project back to the task runner."""
    index = command_index(argv)
    prefix = argv[:argv.index("--")] if "--" in argv else argv
    if index >= len(prefix) or prefix[index] in {"config", "_internal"}:
        return None
    operation = prefix[index]
    plan = prefix[index:index + 2] == ["plan", "deploy"]
    flags = {word.partition("=")[0] for word in prefix[index + 1:]}
    if operation not in DELIVERY | LEDGER | {"device-check", "device-export"} and not plan:
        if device_path:
            raise DevtoolError("--device requires a managed operation")
        return None
    if flags & {"--adapter", "--adapter-sha256"}:
        if profile or device_path:
            raise DevtoolError("portable adapter does not accept project or device selection")
        return None
    explicit = operation in {"device-check", "device-export"} or device_path is not None
    standalone = bool(flags & {"--expected-root", "--instance-root", "--instance-project"})
    if not explicit and not standalone and flags & {"--help", "-h"}:
        return None
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    project_arguments(parser)
    prefix_args = parser.parse_args(argv[:index])
    root = project_root(prefix_args.project)
    project = None
    # Probe only the project for ambiguous task names. Never consult the device
    # selection for ordinary tasks, even if a previous project used a device.
    if not explicit and not standalone:
        selection = find_config(root, config=profile)
        project = read_project(selection.path, root=root, allow_providers=prefix_args.allow_providers)
        if not project.device:
            return project
    args = options(argv)
    need_profile = profile is None and not standalone
    need_device = device_path is None and operation != "device-export"
    keys = ([PROFILE] if need_profile else []) + ([DEVICE] if need_device else [])
    links = snapshot(root, keys) if keys else {}
    if need_profile:
        profile = target(root, links[PROFILE])
        if profile is None and ((root / CONFIG).exists() or (root / CONFIG).is_symlink()):
            profile = root / CONFIG
        if project and (not profile or profile.resolve() != project.config):
            raise DevtoolError("default profile changed during selection; retry")
    if need_device:
        device_path = target(root, links[DEVICE])
    if profile and not project:
        project = read_project(find_config(root, config=profile).path, root=root)
    return run(args, root, project, device_path)


def options(argv):
    parser = argparse.ArgumentParser(prog="devtool", allow_abbrev=False,
                                     epilog="Select inputs with --profile FILE and --device FILE after the operation.")
    parser.add_argument("--project")
    parser.add_argument("operation")
    parser.add_argument("action", nargs="?")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    from .managed import add_options
    add_options(parser)
    seen = set()
    for word in argv:
        if word.startswith("-"):
            flag = word.partition("=")[0]
            if flag != "--grant" and flag in seen or word == "--":
                raise DevtoolError("duplicate option or unsupported device forwarding")
            seen.add(flag)
    return parser.parse_intermixed_args(argv)


def run(args, root, project, device_path):
    from .managed import operate
    auth = args.passwd_file or args.ssh_auth or args.grant or args.allow_test_only
    bundle = any((args.build_id, args.image, args.expected_root,
                  args.existing, args.existing_root))
    ledger = any((args.apply, args.plan_sha256, args.request_id, args.expected_revision,
                  args.instance_root, args.instance_project, args.service, args.tail is not None))
    offline = args.operation in {"device-check", "device-export", "plan"} or args.dry_run or args.plan_only
    if args.cache_from is not None:
        from ..delivery.managed_target import valid_cache_root
        if args.operation != "deploy" or not valid_cache_root(args.cache_from):
            raise DevtoolError("--cache-from requires deploy and a canonical absolute remote root")
    if offline and (auth or ledger):
        raise DevtoolError("offline checks take no authentication, authorization or transaction options")
    if args.plan_only and (args.dry_run or args.operation not in {"deploy", "update"}):
        raise DevtoolError("plan-only requires deploy or update")
    if args.dry_run and args.operation != "deploy":
        raise DevtoolError("dry-run requires deploy")
    if (args.operation in {"plan", "device-export"} or args.dry_run) and bundle:
        raise DevtoolError("use --plan-only to verify a release")
    if args.operation == "device-check" and args.action:
        raise DevtoolError("device-check takes no action")
    if (args.tail is not None or args.service) and args.operation != "logs":
        raise DevtoolError("service and tail require logs")
    if args.operation in {"status", "logs"} and (args.apply or args.grant):
        raise DevtoolError("read-only operation")
    if len(set(args.grant)) != len(args.grant):
        raise DevtoolError("duplicate authorization")
    declaration = project.device if project else None
    if project and not declaration:
        raise DevtoolError("project has no device declaration")
    if args.operation == "device-export":
        if not declaration or device_path or args.action or args.dry_run:
            raise DevtoolError("device-export requires only a project and optional output")
        result = json.dumps(declaration, sort_keys=True, ensure_ascii=False, allow_nan=False)
        if args.output:
            with args.output.open("x", encoding="utf-8") as stream:
                print(result, file=stream)
        else:
            print(result)
        return 0
    if not device_path or args.output:
        raise DevtoolError("choose a device with --device FILE or devtool config --device")
    device, profiles = read_device(root / device_path)
    if args.operation == "device-check" and not bundle:
        if declaration:
            bind(declaration, device, profiles)
        print(json.dumps({"offline": True, "profiles": [declaration["profile"]] if declaration else sorted(profiles),
                          "project_checked": bool(declaration), "image_checked": False}))
        return 0
    if not declaration and (args.operation == "plan" or args.dry_run):
        raise DevtoolError("deployment plan requires a profile")
    if (args.operation, args.action, args.dry_run) in {("plan", "deploy", False), ("deploy", None, True)}:
        graph, _ = bind(declaration, device, profiles)
        print(json.dumps({"mode": "device-plan", "image_checked": False, "activation_allowed": False,
                          "project": declaration["project"], "profile": declaration["profile"], **graph}))
        return 0
    if declaration and args.operation in LEDGER:
        bind(declaration, device, profiles)
    try:
        result = operate(args, root, declaration, device, profiles, project=project)
    except DevtoolError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        raise DevtoolError("invalid deployment inputs or receipt") from None
    print(json.dumps(result, ensure_ascii=False))
    return 0
