"""Device operations are resolved before authentication or task forwarding."""
from __future__ import annotations

import argparse
import json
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
    seen = set()
    for word in argv:
        if word.startswith("-"):
            flag = "--config" if word.startswith("-c") else word.partition("=")[0]
            if flag in seen or word == "--":
                raise DevtoolError("duplicate option or unsupported device forwarding")
            seen.add(flag)
    return parser.parse_intermixed_args(argv)


def main(argv):
    args = options(argv)
    root = project_root(args.project)
    declaration = None
    if args.config is not None:
        config = find_config(root, config=args.config)
        declaration = read_project(config.path, root=root).device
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
    if args.operation == "device-check":
        if args.action or args.dry_run:
            raise DevtoolError("device-check is offline")
        if declaration:
            bind(declaration, device, profiles)
        print(json.dumps({"offline": True, "profiles": [declaration["profile"]] if declaration else sorted(profiles),
                          "project_checked": bool(declaration), "image_checked": False}))
        return 0
    if not declaration:
        raise DevtoolError("deployment requires explicit --config")
    if (args.operation, args.action, args.dry_run) in {("plan", "deploy", False), ("deploy", None, True)}:
        graph, _ = bind(declaration, device, profiles)
        print(json.dumps({"mode": "device-plan", "image_checked": False, "activation_allowed": False,
                          "project": declaration["project"], "profile": declaration["profile"], **graph}))
        return 0
    raise DevtoolError("unsupported device operation or missing verified deployment")
