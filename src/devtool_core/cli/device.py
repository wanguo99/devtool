"""Device operations are resolved before authentication or task forwarding."""
from __future__ import annotations

import argparse
import json
import tomllib
from pathlib import Path

from ..config import find_config, project_root, read_project
from ..config.device import read_device
from ..model import DevtoolError
from ..planning.device import bind


def selected(argv):
    from .arguments import command_index
    index = command_index(argv)
    prefix = argv[:argv.index("--")] if "--" in argv else argv
    return (any(arg.partition("=")[0] == "--device-config" for arg in prefix)
            or (index < len(prefix) and prefix[index] in ("device-check", "device-export")))


def options(argv):
    parser = argparse.ArgumentParser(prog="devtool", allow_abbrev=False)
    parser.add_argument("--project")
    parser.add_argument("-c", "--config")
    parser.add_argument("--device-config", metavar="FILE")
    parser.add_argument("operation")
    parser.add_argument("action", nargs="?")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    from .managed import add_options
    add_options(parser)
    seen = set()
    for word in argv:
        if word.startswith("-"):
            flag = "--config" if word.startswith("-c") else word.partition("=")[0]
            if flag != "--grant" and flag in seen or word == "--":
                raise DevtoolError("duplicate option or unsupported device forwarding")
            seen.add(flag)
    return parser.parse_intermixed_args(argv)


def main(argv):
    args = options(argv)
    from .managed import operate
    auth = args.passwd_file or args.ssh_auth or args.grant or args.allow_test_only
    bundle = any((args.build_id, args.image, args.verifier, args.verifier_sha256, args.expected_root,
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
    root = project_root(args.project)
    declaration = None
    if args.config is not None:
        config = find_config(root, config=args.config)
        project = read_project(config.path, root=root)
        declaration = project.device
        info = tomllib.loads(project.effective_config.decode()).get("project", {})
        if args.operation in {"deploy", "update"} and not args.dry_run or args.operation == "device-check" and bundle:
            args.config = str(config.path)
            if "verifier" in info:
                if args.verifier or args.verifier_sha256:
                    raise DevtoolError("cannot override project verifier")
                args.verifier, args.verifier_sha256 = info["verifier"], info["verifier_sha256"]
        if not declaration:
            raise DevtoolError("project has no device declaration")
    if args.operation == "device-export":
        if not declaration or args.device_config or args.action or args.dry_run:
            raise DevtoolError("device-export requires only a project and optional output")
        result = json.dumps(declaration, sort_keys=True, ensure_ascii=False, allow_nan=False)
        if args.output:
            with args.output.open("x", encoding="utf-8") as stream:
                print(result, file=stream)
        else:
            print(result)
        return 0
    if not args.device_config or args.output:
        raise DevtoolError("choose one --device-config")
    device, profiles = read_device(root / args.device_config)
    if args.operation == "device-check" and not bundle:
        if declaration:
            bind(declaration, device, profiles)
        print(json.dumps({"offline": True, "profiles": [declaration["profile"]] if declaration else sorted(profiles),
                          "project_checked": bool(declaration), "image_checked": False}))
        return 0
    if not declaration and (args.operation == "plan" or args.dry_run):
        raise DevtoolError("deployment plan requires explicit --config")
    if (args.operation, args.action, args.dry_run) in {("plan", "deploy", False), ("deploy", None, True)}:
        graph, _ = bind(declaration, device, profiles)
        print(json.dumps({"mode": "device-plan", "image_checked": False, "activation_allowed": False,
                          "project": declaration["project"], "profile": declaration["profile"], **graph}))
        return 0
    try:
        result = operate(args, root, declaration, device, profiles)
    except DevtoolError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        raise DevtoolError("invalid deployment inputs or receipt") from None
    print(json.dumps(result, ensure_ascii=False))
    return 0
