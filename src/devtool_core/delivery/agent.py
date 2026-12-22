"""Invoke a configured host agent over the deployment's authenticated transport."""
import hashlib
import json
from pathlib import Path
import re
import shlex

from ..model import DevtoolError
from ..runtime import external_environment
from .managed_target import transport
from .tar_sync import _transfer


def invoke(args, device, settings):
    executable = settings.get("agent")
    op, key = args.operation, args.key
    if not executable:
        raise DevtoolError("deployment.agent is not configured")
    if op == "submit":
        if not re.fullmatch("[a-f0-9]{64}", args.approval or ""):
            raise DevtoolError("submit requires --approval SHA256")
    elif args.approval is not None:
        raise DevtoolError("--approval only applies to submit")
    if op == "upload":
        inbox = settings.get("agent_inbox")
        path = Path(key or "")
        if not inbox or not path.is_file() or path.is_symlink():
            raise DevtoolError("expected agent_inbox and a regular archive")
        with path.open("rb") as stream:
            key = hashlib.file_digest(stream, "sha256").hexdigest()
    elif op == "services":
        if key is not None:
            raise DevtoolError("services takes no key")
    elif not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}", key or ""):
        raise DevtoolError("invalid agent key")
    if args.dry_run:
        print(json.dumps(dict(mode="offline-plan", operation=op, key=key)))
        return 0
    with transport(device) as run:
        if op == "upload":
            _transfer(["rsync", "--protect-args", "--partial-dir=.partial", "--checksum", "--no-whole-file",
                       "--stats", "--no-human-readable", "-e", shlex.join(run.ssh[:-2]), "--",
                       str(path.resolve()), f"{run.ssh[-1]}:{inbox}/{key}"], external_environment())
            print(key)
            return 0
        command = [executable, op] + ([key] if key else [])
        if op == "submit":
            command.extend(["--approval", args.approval])
        result = run(shlex.join(command))
        if result.returncode or len(result.stdout) > 65536:
            raise DevtoolError("agent unavailable or rejected request, check receipt before retrying")
        try:
            row = json.loads(result.stdout)
        except ValueError:
            raise DevtoolError("invalid agent response") from None
        if not isinstance(row, dict) or row.get("ok") is not True:
            raise DevtoolError("agent rejected request")
        if op == "submit" and (not isinstance(row.get("data"), dict) or
                               row["data"].get("approval") != args.approval or row["data"].get("id") != key):
            raise DevtoolError("agent receipt mismatch, query the original request")
        print(json.dumps(row.get("data"), ensure_ascii=False))
        if op in ("submit", "receipt") and (not isinstance(row.get("data"), dict) or
                                            row["data"].get("phase") != "success"):
            return 1
        return 0


def guard_direct(run, settings, services, *, remove_image=False):
    """Check the live registry before a direct mutation, including alternate profiles."""
    executable = settings.get("agent")
    if not executable:
        return
    path = shlex.quote(executable)
    probe = run(f"if test -e {path} || test -L {path}; then {path} services; "
                f"elif test -x {shlex.quote(str(Path(executable).parent))}; then echo absent; else exit 1; fi")
    if probe.returncode or len(probe.stdout) > 65536:
        raise DevtoolError("deployment agent scope unavailable")
    if probe.stdout.strip() == "absent":
        return
    try:
        row = json.loads(probe.stdout)
        projects, containers = row["data"]["projects"], row["data"]["containers"]
        if row["ok"] is not True or not all(isinstance(items, list) and
                all(isinstance(name, str) and name for name in items) for items in (projects, containers)):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise DevtoolError("invalid deployment agent scope") from None
    if (settings["project"] in projects or (remove_image and projects)
            or any(service.get("container_name") in containers for service in services.values())):
        raise DevtoolError("target registered with deployment agent, use deploy agent")
