"""Explicit remote workspace initialization; no application data or deployment."""
from pathlib import Path, PurePosixPath
import json
import subprocess
import sys

from ..config import ConfigNotFound, find_config, project_root, read_identity
from ..model import DEFAULT_REMOTE_PREFIX, DevtoolError
from ..runtime.remote_workspace import prepare, workspace_target
from ..runtime.naming import project_origin, scoped_prefixes, workspace_origin


def add_parser(sub):
    remote = sub.add_parser("remote", help="prepare a persistent SSH workdir and matching Devtool executable")
    actions = remote.add_subparsers(dest="remote_action", required=True)
    p = actions.add_parser("prepare", help="create/reuse a remote workdir without deploying project files")
    p.add_argument("--host", required=True, help="SSH user@hostname")
    p.add_argument("--port", type=int, default=22)
    p.add_argument("--identity", default="", help="existing local SSH identity file")
    p.add_argument("--workdir", help="explicit absolute remote directory (default: derived from configured prefix)")
    p.add_argument("--distribution", type=Path, help="release directory containing linux-ARCH/devtool and checksum")
    p.add_argument("--dry-run", action="store_true", help="resolve the remote path without SSH or file changes")


def main(args, profile, *, password_host=None, password=None):
    root = project_root(args.project)
    try:
        selection = find_config(args.project, config=profile)
        project = read_identity(selection.path, root=selection.root)
        prefix = project.remote_workspace_prefix
        prefixes = project.prefixes
    except ConfigNotFound:
        prefix = DEFAULT_REMOTE_PREFIX
        prefixes = {}
    origin = project_origin(root)
    target, shared, userdir = workspace_target(root, args.host, args.port, args.identity, args.workdir, prefix, origin)
    owner = workspace_origin(root, target, origin)
    distribution = (root / args.distribution.expanduser()).resolve() if args.distribution else None
    result = {"workdir": target.workdir, "engine": str(PurePosixPath(target.workdir) / "devtool"),
              "host": target.host, "port": target.port, "prefix": prefix, "shared_root": shared or None,
              "local_user": owner.local_user, "local_user_key": owner.local_user_key, "workspace_id": owner.workspace_id,
              "user_prefixes": scoped_prefixes(prefixes, owner), "labels": owner.labels()}
    if args.dry_run:
        result.update(status="planned", architecture=None, sha256=None)
    else:
        try:
            if password_host is not None:
                from ..runtime.ssh_session import password_session
                if password_host and password_host != target.host:
                    raise DevtoolError("Password session destination differs from remote target")
                with password_session(target.host, password, port=target.port):
                    result.update(prepare(root, target, shared, userdir, distribution, owner))
            else:
                result.update(prepare(root, target, shared, userdir, distribution, owner))
        except subprocess.CalledProcessError as exc:
            print(f"devtool remote: preparation failed (exit {exc.returncode})", file=sys.stderr)
            return 255 if exc.returncode == 255 else 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
