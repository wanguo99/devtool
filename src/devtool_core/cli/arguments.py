"""Common CLI grammar, project flags and explicit parameter overrides."""
from __future__ import annotations

import argparse

from .. import __version__
from ..model import DevtoolError


ACTIONS = ("download", "build", "deploy", "start", "stop", "update")


def task_arguments(parser, options=()):
    parser.add_argument("--set", dest="overrides", action="append", default=[], metavar="NAME=VALUE",
                        help="override a declared non-secret project parameter")
    parser.add_argument("--dry-run", action="store_true", help="print the plan without executing")
    parser.add_argument("--check", action="store_true", help="read-only local input/command preflight")
    parser.add_argument("--json", action="store_true", help="print operation JSON; stream command output to stderr")
    for flag,option in dict(options).items():
        dest="project_option_"+flag.replace("-","_")
        if option.value is None:
            parser.add_argument("--"+flag,dest=dest,action="append",help=f"set project parameter {option.parameter}")
        else:
            value=str(option.value).lower() if isinstance(option.value,bool) else str(option.value)
            parser.add_argument("--"+flag,dest=dest,action="append_const",const=value,help=f"set {option.parameter}={value}")


def action_parsers(subparsers, extra_actions=(), options=()):
    for action in (*ACTIONS, *extra_actions):
        item = subparsers.add_parser(action, help=f"run the project's {action} task")
        item.add_argument("module", nargs="?", help="project module (default from configuration)")
        if action == "download":
            item.add_argument("--refresh", action="store_true", help="fetch existing Git origins or pull configured images")
        task_arguments(item,options)
    task = subparsers.add_parser("task", help="execute a named project task")
    task.add_argument("name")
    task_arguments(task,options)
    direct = subparsers.add_parser("exec", help="run an explicit local command using the recorded executor")
    direct.add_argument("--timeout", type=int)
    direct.add_argument("--interrupt-policy", choices=("terminate", "drain"), default="terminate")
    direct.add_argument("--termination-grace-seconds", type=int, default=3)
    direct.add_argument("--dry-run", action="store_true")
    direct.add_argument("--check", action="store_true")
    direct.add_argument("--json", action="store_true")
    direct.add_argument("argv", nargs=argparse.REMAINDER, help="-- COMMAND [ARG ...]")


CORE_COMMANDS = {"config", "init", "list", "validate", "plan", "history", "show", "task", "exec", "artifact", "remote"}


def command_index(argv):
    """Locate the outer action without loading project code."""
    index = 0
    while index < len(argv):
        value = argv[index]
        if value == "--project":
            index += 2
        elif value.startswith("--project=") or value == "--allow-providers":
            index += 1
        else:
            break
    return index


def selections(argv):
    """Extract only command-local selectors. Never consume forwarded task arguments."""
    index = command_index(argv)
    if index >= len(argv) or argv[index] in ("config", "_internal"):
        return argv, None, None
    clean = argv[:index + 1]
    chosen = {}
    i = index + 1
    while i < len(argv):
        word = argv[i]
        if word == "--":
            clean.extend(argv[i:])
            break
        flag, sep, value = word.partition("=")
        if flag in ("-c", "--config", "--device-config"):
            raise DevtoolError("use --profile FILE and --device FILE after the command")
        if flag in ("--profile", "--device"):
            if not sep:
                i += 1
                value = argv[i] if i < len(argv) else ""
            if not value or value.startswith("-") or flag in chosen:
                raise DevtoolError(f"expected one {flag} FILE after the command")
            chosen[flag] = value
        else:
            clean.append(word)
        i += 1
    return clean, chosen.get("--profile"), chosen.get("--device")


def selected_action(argv):
    index=command_index(argv)
    if index < len(argv) and argv[index] == "plan":
        index += 1
    return argv[index] if index < len(argv) else ""


def project_arguments(parser):
    parser.add_argument("--project", metavar="DIR", help="project root directory (default: search upward)")
    parser.add_argument("--allow-providers", action="store_true", help="enable reviewed project-local Python providers")


def parser(extra_actions=(), options=(), *, remote=False):
    root = argparse.ArgumentParser(prog="devtool", description="Project-defined engineering command runner",
                                   epilog="Use COMMAND --profile FILE and, for managed operations, --device FILE. Pass task arguments after --.",
                                   allow_abbrev=False)
    root.add_argument("--version", action="version", version=__version__)
    project_arguments(root)
    sub = root.add_subparsers(dest="command", required=True)
    selection = sub.add_parser("config", allow_abbrev=False,
                               help="choose a default profile and device",
                               description="Select both interactively, or specify only the choices to change.")
    for flag in ("profile", "device"):
        selection.add_argument("--" + flag, nargs="?", const=True, action="append", metavar="FILE",
                               help=f"set {flag} or open its menu if FILE is omitted")
    mode = selection.add_mutually_exclusive_group()
    mode.add_argument("--show", action="store_true", help="show and validate current choices")
    mode.add_argument("--clear", action="store_true", help="forget both choices without deleting inputs")
    action_parsers(sub, extra_actions,options)
    plan = sub.add_parser("plan", help="print a read-only execution plan")
    action_parsers(plan.add_subparsers(dest="planned", required=True), extra_actions,options)
    listing = sub.add_parser("list", help="list available tasks and aliases")
    listing.add_argument("--json", action="store_true")
    sub.add_parser("validate", help="validate configuration without executing tasks")
    sub.add_parser("artifact", help="create, verify or prepare artifact manifests")
    if remote:
        from .remote import add_parser
        add_parser(sub)
    else:
        sub.add_parser("remote", help="prepare a persistent SSH workdir and matching Devtool executable")
    history = sub.add_parser("history", help="show operation records for this project")
    history.add_argument("--limit", type=int, default=20)
    show = sub.add_parser("show", help="show a single operation record")
    show.add_argument("operation")
    init = sub.add_parser("init", help="create a minimal devtool.toml without overwriting existing files")
    init.add_argument("--name", default=None)
    return root


def overrides(items: list[str]):
    values = {}
    for item in items:
        key, separator, value = item.partition("=")
        if not separator or key in values:
            raise DevtoolError("--set requires unique NAME=VALUE assignments")
        values[key] = value
    return values


def forwarded_arguments(argv, options=()):
    """Consume only engine controls; leave application arguments in their order."""
    controls = argparse.ArgumentParser(prog="devtool", add_help=False, allow_abbrev=False)
    task_arguments(controls, options)
    return controls.parse_known_args(argv)
