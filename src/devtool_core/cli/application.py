"""Command line interface for project-defined tasks."""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
import sys

from ..config import CONFIG, ConfigNotFound, find_config, read_project, read_identity, project_name, project_root, config_path
from ..config.selection import select_default, select_interactive
from ..config.identity import default_config_path
from ..model import DevtoolError, Project, Plan, Step, identifier, ID
from ..planning.planner import action_task, make_plan
from ..execution.runner import execute
from ..execution.preflight import inspect_plan
from ..execution.state import StateStore, state_directory
from ..execution.secrets import secret_values
from ..runtime.ssh_session import command_options, password_session, endpoint
from .arguments import ACTIONS, CORE_COMMANDS, command_index, selected_action, parser, overrides, forwarded_arguments, project_arguments


def init_project(path: str | None, name: str | None, config: str | None = None):
    directory = Path(path or Path.cwd()).expanduser().resolve()
    if not directory.is_dir():
        raise DevtoolError("init requires an existing directory")
    name = identifier(name or project_name(directory), "project name (use --name to override)")
    destination = default_config_path(directory, new=CONFIG) if config is None else config_path(directory, config)
    destination.parent.mkdir(parents=True, exist_ok=True)
    content = (f'schema = 1\n\n[project]\nname = "{name}"\n\n'
               '[commands]\ntest = ["python3", "-c", "print(\'devtool ready\')"]\n')
    with destination.open("x", encoding="utf-8") as stream:
        stream.write(content)
    print(destination)


def project_context(args, allow_adhoc=False, direct=False):
    try:
        selection = find_config(args.project, config=args.config)
        return (read_identity(selection.path, root=selection.root, include_transfer_history=direct) if allow_adhoc
                else read_project(selection.path, root=selection.root, allow_providers=args.allow_providers))
    except ConfigNotFound:
        if not allow_adhoc:
            raise
        directory = project_root(args.project)
        return Project("adhoc", directory, {}, {}, {})


def direct_plan(project, args):
    argv = list(args.argv)
    if argv and argv[0] == "--":
        argv.pop(0)
    if not argv or not argv[0] or any("\0" in item for item in argv):
        raise DevtoolError("exec requires -- COMMAND [ARG ...]")
    if args.timeout is not None and args.timeout < 1:
        raise DevtoolError("exec timeout must be positive")
    if args.termination_grace_seconds < 1:
        raise DevtoolError("exec termination grace must be positive")
    info = {}
    if project.transfer_history.enabled:
        from ..runtime.rsync import prepare_rsync
        argv, info = prepare_rsync(tuple(argv))
    env = {"LC_ALL": "C"} if info else {}
    if project.config is not None:
        env["DEVTOOL_CONFIG"] = str(project.config)
        env["DEVTOOL_PROJECT_ROOT"] = str(project.root)
        from ..runtime.naming import project_naming_environment
        env.update(project_naming_environment(project))
    step = Step("exec", 1, tuple(argv), project.root, env=env,
                timeout=args.timeout, transfer_info=info, interrupt_policy=args.interrupt_policy,
                termination_grace_seconds=args.termination_grace_seconds)
    return Plan(project.name, project.root, "exec", ("exec",), (step,), {}, ("project",),
                transfer_history=project.transfer_history, config=project.config)


def finish_plan(plan, *, display=False, check=False, json_output=False, password_host=None, password=None):
    if display or check:
        data = plan.public()
        status = 0
        if check:
            checks = inspect_plan(plan)
            data["preflight"] = checks
            missing_paths = [str(path) for mapping in (plan.required_paths, plan.verify_manifests) for paths in mapping.values() for path in paths if not path.exists()]
            data["missing_required_paths"] = missing_paths
            missing_tools = [tool for tools in plan.required_tools.values() for tool in tools if not shutil.which(tool)]
            data["missing_required_tools"] = missing_tools
            status = 0 if not missing_paths and not missing_tools and all(item["cwd_exists"] and item["command_available"] and not item["missing_secret_references"] and not item["missing_tools"] for item in checks) else 1
        print(json.dumps(secret_values(plan).data(data), indent=2, ensure_ascii=False))
        return status
    if password_host is not None:
        host, port = endpoint(plan, password_host)
        with password_session(host, password, port=port):
            return execute(plan, json_output=json_output)
    return execute(plan, json_output=json_output)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        from . import device
        if device.selected(argv):
            return device.main(argv)
        argv, password_host, auth_selected, password = command_options(argv)
    except (OSError, DevtoolError) as exc:
        print(f"devtool: {exc}", file=sys.stderr)
        return 2
    index=command_index(argv)
    if index < len(argv) and any(word.split('=',1)[0] in ('--adapter-sha256','--adapter') for word in argv[index+1:]):
        from .firmware import explicit, main as firmware_main
        if explicit(argv[index], argv[index+1:]):
            return firmware_main(argv[index], argv[index+1:], password_host=password_host, password=password)
    if auth_selected and (index >= len(argv) or argv[index] in ("artifact", "_internal")):
        print("devtool: --ssh-auth is for explicit remote adapter or forwarded task operations", file=sys.stderr)
        return 2
    if index<len(argv) and argv[index]=="artifact":
        from .artifact import main as artifact_main
        global_parser = argparse.ArgumentParser(add_help=False)
        project_arguments(global_parser)
        prefix = global_parser.parse_args(argv[:index])
        arguments = argv[index+1:]
        try:
            if prefix.config is not None:
                root = find_config(prefix.project, config=prefix.config).root
            else:
                root = project_root(prefix.project)
            if (prefix.project or prefix.config) and not any(a == "--root" or a.startswith("--root=") for a in arguments):
                arguments += ["--root", str(root)]
            return artifact_main(arguments)
        except (DevtoolError, OSError) as exc:
            print(f"devtool: {exc}", file=sys.stderr)
            return 2
    if argv and argv[0] == "_internal":
        from .internal import internal_main
        return internal_main(argv[1:])
    action = selected_action(argv)
    extra = (action,) if ID.fullmatch(action) and action not in (*ACTIONS, *CORE_COMMANDS) else ()
    forwarded = ()
    if action != "exec" and "--" in argv:
        split = argv.index("--")
        forwarded = tuple(argv[split+1:])
        argv = argv[:split]
    try:
        preloaded=None
        # Project-specific flags are an optional configuration extension. Load
        # the project once before parsing them; never load providers for help.
        if ID.fullmatch(action) and (action not in CORE_COMMANDS or action == "task"):
            prefix_parser=argparse.ArgumentParser(add_help=False)
            project_arguments(prefix_parser)
            prefix=prefix_parser.parse_args(argv[:command_index(argv)])
            if "--help" not in argv and "-h" not in argv:
                preloaded=project_context(prefix)
        if (preloaded and any(task.forward_args for task in preloaded.tasks.values()) and action not in CORE_COMMANDS
                and not (action == "download" and "--refresh" in argv)):
            outer_index = command_index(argv)
            planned = argv[outer_index] == "plan"
            controls, business = forwarded_arguments(argv[outer_index + 1 + int(planned):], preloaded.options)
            # Engine controls can precede the selection. Business flags are
            # opaque; an explicit module (if any) precedes those flags.
            selected = business[0] if business and not business[0].startswith("-") else None
            try:
                requested = action_task(preloaded, action, selected)
            except DevtoolError:
                requested = None
            if requested and preloaded.tasks[requested].forward_args:
                supplied = list(controls.overrides)
                for flag, option in preloaded.options.items():
                    for value in getattr(controls, "project_option_" + flag.replace("-", "_"), None) or []:
                        supplied.append(f"{option.parameter}={value}")
                plan = make_plan(preloaded, requested, overrides(supplied),
                                 forwarded=(*business[int(selected is not None):], *forwarded))
                return finish_plan(plan, display=planned or controls.dry_run,
                                   check=controls.check, json_output=controls.json,
                                   password_host=None if "--plan-only" in (*business, *forwarded) else password_host, password=password)
        args=parser(extra,preloaded.options if preloaded else {}, remote=action == "remote").parse_args(argv)
        if args.command == "remote":
            if forwarded:
                raise DevtoolError("remote prepare does not accept forwarded arguments")
            from .remote import main as remote_main
            return remote_main(args, password_host=password_host, password=password)
        if forwarded and action in {"config", "init", "list", "validate", "history", "show"}:
            raise DevtoolError("arguments after -- are only for project tasks or exec")
        if auth_selected and action in ("config", "init", "list", "validate", "history", "show", "exec"):
            raise DevtoolError("SSH authentication options require a native SSH task or cooperating remote adapter")
        if args.command == "config":
            if args.file:
                if args.menu or args.show or args.migrate:
                    raise DevtoolError("config FILE cannot be combined with --menu or --show")
                if args.config is not None:
                    raise DevtoolError("choose either -c for a temporary selection or config FILE for the default")
                selection = select_default(args.project, args.file, allow_providers=args.allow_providers)
            elif args.migrate:
                if args.config is not None:
                    raise DevtoolError("config --migrate cannot be combined with -c")
                old = find_config(args.project)
                selection = select_default(old.root, old.path, allow_providers=args.allow_providers)
            elif args.menu or (not args.show and args.config is None and sys.stdin.isatty()):
                if args.config is not None:
                    raise DevtoolError("config --menu cannot be combined with -c")
                selection = select_interactive(args.project, allow_providers=args.allow_providers)
                if selection is None:
                    print("Configuration unchanged.")
                    return 0
            else:
                selection = find_config(args.project, config=args.config)
            print(selection.path)
            return 0
        if args.command == "init":
            init_project(args.project, args.name, args.config)
            return 0
        action = args.planned if args.command == "plan" else args.command
        project = preloaded or project_context(args, allow_adhoc=action in ("exec","history","show"), direct=action=="exec")
        if args.command in ("history", "show"):
            store = StateStore(state_directory(project.name, project.root))
            data = store.history(args.limit) if args.command == "history" else store.read(args.operation)
            print(json.dumps(data, indent=2, ensure_ascii=False))
            return 0
        if args.command in ("list","validate"):
            if args.command == "validate" or args.json:
                print(json.dumps({"schema":1,"project":project.name,"root":str(project.root),
                                  "tasks":[{"name":name,"description":task.description,"dependencies":list(task.dependencies)} for name,task in sorted(project.tasks.items())],
                                  "aliases":project.aliases,
                                  **({"config":str(project.config)} if project.config else {}),
                                  **({"disabled_tasks": list(project.disabled_tasks)} if project.disabled_tasks else {}),
                                  "options":{name:{"parameter":option.parameter,"value":option.value} for name,option in project.options.items()}},ensure_ascii=False,indent=2))
                return 0
            for key, task in sorted(project.tasks.items()):
                print(f"{key}\t{task.description}")
            for key, target in sorted(project.aliases.items()):
                print(f"{key}\t(alias for {target})")
            for key in sorted(project.disabled_tasks):
                print(f"{key}\t(disabled)")
            return 0
        if action == "exec":
            plan = direct_plan(project,args)
        else:
            requested = (args.name if action == "task" else
                         action_task(project, "download-refresh" if action == "download" and args.refresh else action, args.module))
            supplied=list(args.overrides)
            for flag,option in project.options.items():
                for value in getattr(args,"project_option_"+flag.replace("-","_"),None) or []:
                    supplied.append(f"{option.parameter}={value}")
            plan = make_plan(project, requested, overrides(supplied), forwarded=forwarded)
        return finish_plan(plan, display=args.command == "plan" or args.dry_run,
                           check=args.check, json_output=args.json, password_host=password_host, password=password)
    except KeyboardInterrupt:
        print("devtool: interrupted", file=sys.stderr)
        return 130
    except (DevtoolError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"devtool: {exc}", file=sys.stderr)
        return 2
