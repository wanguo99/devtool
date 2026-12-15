"""Public command grammar."""
import argparse
from .. import __version__

ACTIONS = {
    "config": ("set", "show", "clear"),
    "source": ("download", "update", "remove"),
    "build": (),
    "clean": (),
    "distclean": (),
    "deploy": ("install", "update", "start", "restart", "stop", "clean", "status", "logs"),
}


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)


def parse(argv):
    parser = Parser(prog="devtool")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--project")
    parser.set_defaults(usage_help=parser.print_help)
    groups = parser.add_subparsers(dest="group")
    for group, actions in ACTIONS.items():
        parent = groups.add_parser(group)
        parent.set_defaults(usage_help=parent.print_help)
        if not actions:
            parent.set_defaults(usage_help=None, action=group)
            parent.add_argument("task", nargs="?")
            parent.add_argument("--config")
            if group == "build":
                modes = parent.add_mutually_exclusive_group()
                for mode in ("debug", "release"):
                    modes.add_argument("--" + mode, dest="profile", action="store_const", const=mode)
                parent.add_argument("--jobs", type=int)
            continue
        commands = parent.add_subparsers(dest="action")
        for action in actions:
            cmd = commands.add_parser(action)
            cmd.set_defaults(usage_help=None, task=None)
            if group == "config":
                for kind in ("build", "deploy"):
                    if action == "set":
                        cmd.add_argument("--" + kind, action="append", nargs="?")
                    elif action == "clear":
                        cmd.add_argument("--" + kind, action="store_true", default=None)
                continue
            cmd.add_argument("task", nargs=None if action == "remove" else "?")
            cmd.add_argument("--config")
            if group == "deploy":
                cmd.add_argument("--dry-run", action="store_true")
                cmd.add_argument("--grant", action="append", default=[])
                cmd.add_argument("--allow-test-only", action="store_true")
    args = parser.parse_args(argv)
    if getattr(args, "jobs", None) is not None and args.jobs < 1:
        parser.error("--jobs must be positive")
    return args
