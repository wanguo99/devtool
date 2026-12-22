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
        result = run(shlex.join([executable, op] + ([key] if key else [])))
        if result.returncode or len(result.stdout) > 65536:
            raise DevtoolError("agent unavailable or rejected request, check receipt before retrying")
        try:
            row = json.loads(result.stdout)
        except ValueError:
            raise DevtoolError("invalid agent response") from None
        if not isinstance(row, dict) or row.get("ok") is not True:
            raise DevtoolError("agent rejected request")
        print(json.dumps(row.get("data"), ensure_ascii=False))
        if op in ("submit", "receipt") and (not isinstance(row.get("data"), dict) or
                                            row["data"].get("phase") != "success"):
            return 1
        return 0
