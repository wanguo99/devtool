"""Public interface for component firmware projects, separate from the task graph."""
import argparse
import os

from ..config import ConfigNotFound, find_config, read_project
from ..model import DevtoolError
from .arguments import command_index, project_arguments

DEVELOPMENT = {
    "config": "Select a project and device",
    "download": "Prepare sources and image dependencies",
    "build": "Compile and seal firmware",
    "deploy": "Install a complete release on an empty instance",
    "update": "Update an existing instance",
}
OPERATIONS = {
    "start": "Start the current or staged release",
    "stop": "Stop the managed instance",
    "status": "Inspect the active release and pending operations",
    "logs": "Read service logs",
    "rollback": "Restore the previous release",
    "clean": "Preview scoped cleanup",
}
MAINTENANCE = {"source-lock", "protect-firmware", "release-local-reference",
               "recover", "cancel-transfer", "restore-retired"}


def entry(argv, profile):
    """Resolve help without evaluating providers or reading device inputs."""
    index = command_index(argv)
    words = argv[index:]
    words = words[:words.index("--")] if "--" in words else words
    command = words[0] if words else ""
    if command in {"config", "_internal", "--version"}:
        return False
    scoped = os.environ.get("DEVTOOL_WORKFLOW") == "firmware"
    help_requested = not words or bool({"-h", "--help"}.intersection(words))
    prefix = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    project_arguments(prefix)
    args = prefix.parse_args(argv[:index])
    project = None
    standalone = profile is None and any(w.partition("=")[0] in
                                         {"--expected-root", "--instance-root", "--instance-project"} for w in words)
    if not standalone and (not scoped or help_requested):
        try:
            selection = find_config(args.project, config=profile)
        except ConfigNotFound:
            pass
        except DevtoolError:
            if not scoped and not help_requested and command in ("init", "exec", "history", "show", "artifact"):
                return False
            raise
        else:
            from ..config.identity import has_members
            if has_members(selection):
                scoped = True
                if help_requested:
                    project = read_project(selection.path, root=selection.root)
    if not scoped and not (standalone and command == "clean" and "--remote" in words):
        return False
    if not help_requested:
        if command not in DEVELOPMENT and command not in OPERATIONS and command not in MAINTENANCE:
            raise DevtoolError("unknown firmware command; see devtool --help")
        if any(w.partition("=")[0] in {"--check", "--plan-only", "--adapter", "--adapter-sha256"} for w in words):
            raise DevtoolError("unsupported firmware option; see command --help")
        if command == "clean":
            scopes = [w for w in words if w in ("--local", "--remote")]
            kinds = [w for w in words if w in ("--instance", "--cache", "--images")]
            if len(scopes) != 1 or "--" in argv[index:]:
                raise DevtoolError("clean requires one of --local or --remote")
            if scopes == ["--local"] and not kinds:
                argv[index:] = ["retire-local", "--", *(w for w in words[1:] if w not in ("--local", "--json"))]
            elif scopes == ["--remote"] and len(kinds) == 1:
                argv[index:] = [{"--instance": "clean", "--cache": "clean-cache", "--images": "clean-images"}[kinds[0]],
                                *(w for w in words[1:] if w not in scopes + kinds)]
            else:
                raise DevtoolError("use --local --kind image|target or --remote --instance|--cache|--images")
        return False
    if command in ("", "-h", "--help"):
        print("Usage: devtool COMMAND [--profile FILE] [--device FILE] [OPTIONS]")
        for title, actions in (("Development", DEVELOPMENT), ("Operations", OPERATIONS)):
            print(f"\n{title}:")
            for key, description in actions.items():
                print(f"  {key:12} {description}")
        print("\nUse COMMAND --help for options. See the maintenance guide for recovery.")
        return True
    if command in MAINTENANCE:
        return False
    if command not in DEVELOPMENT and command not in OPERATIONS:
        raise DevtoolError("unknown firmware command; see devtool --help")
    print(f"devtool {command}  {(DEVELOPMENT | OPERATIONS)[command]}")
    if command in ("download", "build", "update"):
        if project:
            choices = project.components["components"]
            if command == "download":
                choices = [t[9:] for t in project.tasks if t.startswith("download.") and t != "download.all"]
            print("Optional module: " + ", ".join(sorted(choices)))
        else:
            print("Select a profile to see available modules.")
    print("--profile FILE")
    if command not in ("build", "download"):
        print("--device FILE")
    if command in ("download", "build", "deploy", "update"):
        print("--dry-run  Preview offline without executing")
    if command == "build":
        print("--image-only  Repackage verified targets without compiling")
        print("Explicit inputs: --target KEY=DIR, --reuse KEY=DIR --reuse-root KEY=SHA, --retain-from DIR --retain-root SHA")
    if command == "clean":
        print("--local --build-id ID --kind image|target --local-only OR --remote --instance|--cache|--images")
        print("Preview first. Apply with --apply --plan-sha256 SHA and the required revision.")
    if command == "build" and project:
        for flag, option in project.options.items():
            print("--" + flag + (" VALUE" if option.value is None else ""))
    if command == "download":
        print("--refresh")
    if command in ("deploy", "update"):
        print("--build-id ID | --image DIR --expected-root SHA256")
    if command in ("deploy", "update", "start", "rollback"):
        print("--grant NAME")
    print("--json")
    if command == "logs":
        print("--service NAME --tail COUNT")
    return True


def build(project, words):
    from ..planning.components import build_plan
    from .arguments import task_arguments, overrides

    parser = argparse.ArgumentParser(prog="devtool build", allow_abbrev=False)
    task_arguments(parser, project.options)
    parser.add_argument("module", nargs="?")
    parser.add_argument("--image-only", action="store_true")
    flags = ("target", "reuse", "reuse-root", "retain-from", "retain-root")
    for name in flags:
        parser.add_argument("--" + name, action="append", default=[])
    args = parser.parse_intermixed_args(words)
    if args.check:
        raise DevtoolError("use build --dry-run")
    packaging = ["--" + flag + "=" + value for flag in flags
                 for value in getattr(args, flag.replace("-", "_"))]
    supplied = list(args.overrides)
    for flag, option in project.options.items():
        for value in getattr(args, "project_option_" + flag.replace("-", "_"), None) or []:
            supplied.append(f"{option.parameter}={value}")
    return build_plan(project, args.module, overrides(supplied), image_only=args.image_only,
                      packaging=packaging), args
