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


def validate_key(key):
    if not isinstance(key, str) or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}", key):
        raise DevtoolError("invalid agent key")
    return key


def validate_digest(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise DevtoolError("expected SHA256 digest")
    return value


def query(run, executable, op, key=None, digest=None):
    command = [executable, op]
    if key is not None:
        command.append(validate_key(key))
    if digest is not None:
        command.extend(["--evidence" if op == "verify" else "--approval", validate_digest(digest)])
    result = run(shlex.join(command))
    if result.returncode or len(result.stdout) > 65536:
        raise DevtoolError("agent unavailable or rejected request, check receipt before retrying")
    try:
        row = json.loads(result.stdout)
        if row["ok"] is not True:
            raise ValueError
        data = row["data"]
    except (TypeError, KeyError, ValueError):
        raise DevtoolError("invalid agent response") from None
    if op in ("submit", "verify", "receipt", "approval", "uploads"):
        if op == "receipt" and data == {"phase":"unknown"}:
            return data
        if not isinstance(data, dict) or data.get("id") != key:
            raise DevtoolError("agent receipt mismatch, query the original request")
        if op == "verify":
            accepted = data.get("evidence") == digest or (
                data.get("recovering") is True and data.get("failed_evidence") == digest)
        else:
            accepted = digest is None or data.get("approval") == digest
        if not accepted:
            raise DevtoolError("agent receipt mismatch, query the original request")
    return data


def display(op, data):
    print(json.dumps(data, ensure_ascii=False))
    if op in ("submit", "verify", "receipt"):
        if data.get("phase") in ("waiting_verification", "reserved", "awaiting_commit", "commit_prepared", "commit_recorded"):
            return 3
        return int(data.get("phase") != "success")
    return 0


def stage(run, settings, key, digest, path):
    with path.open("rb") as stream:
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
    size = path.stat().st_size

    def check():
        info = query(run, settings["agent"], "uploads", key, digest)
        matches = [f for f in info["files"] if f["sha256"] == sha and f["size"] == size]
        if len(matches) != 1 or matches[0]["path"] != f"{key}/{sha}":
            raise DevtoolError("file outside approved manifest")
        row = matches[0]
        offset = row["offset"]
        if type(offset) is not int or not 0 <= offset <= size:
            raise DevtoolError("invalid upload offset")
        prefix = hashlib.sha256()
        with path.open("rb") as stream:
            remaining = offset
            while remaining:
                chunk = stream.read(min(remaining, 1048576))
                if not chunk:
                    raise DevtoolError("local file changed")
                remaining -= len(chunk)
                prefix.update(chunk)
        if offset and prefix.hexdigest() != row["prefix_sha256"]:
            raise DevtoolError("staged bytes differ")
        return offset == size
    if not check():
        _transfer(["rsync", "--protect-args", "--mkpath", "--partial", "--checksum", "--no-whole-file",
                   "--stats", "--no-human-readable", "-e", shlex.join(run.ssh[:-2]), "--",
                   str(path.resolve()), f"{run.ssh[-1]}:{settings['agent_inbox']}/{key}/{sha}"], external_environment())
        if not check():
            raise DevtoolError("upload incomplete")
    print(sha)
    return 0


def invoke(args, device, settings):
    executable = settings.get("agent")
    op, key = args.operation, args.key
    if not executable:
        raise DevtoolError("deployment.agent is not configured")
    evidence, archive = getattr(args, "evidence", None), getattr(args, "file", None)
    if ((args.approval is not None) != (op in ("submit", "uploads", "upload"))
            or (evidence is not None) != (op == "verify") or (archive is not None) != (op == "upload")):
        raise DevtoolError("check --approval, --evidence and --file for selected operation")
    digest = evidence if op == "verify" else args.approval
    if digest is not None:
        validate_digest(digest)
    if op == "services":
        if key is not None:
            raise DevtoolError("services takes no key")
    else:
        validate_key(key)
    if op == "upload" and (not settings.get("agent_inbox") or not Path(archive).is_file() or Path(archive).is_symlink()):
        raise DevtoolError("expected agent_inbox and a regular archive")
    if args.dry_run:
        print(json.dumps(dict(mode="offline-plan", operation=op, key=key)))
        return 0
    with transport(device) as run:
        if op == "upload":
            return stage(run, settings, key, digest, Path(archive))
        if settings.get("agent_observer") and op in ("services", "service"):
            if scope_for(run, settings) is None:
                executable = settings["agent_observer"]
        return display(op, query(run, executable, op, key, digest))


def route(args, deployment):
    settings = deployment.settings
    executable = settings.get("agent")
    request, approval = getattr(args, "request", None), getattr(args, "approval", None)
    required = settings.get("agent_only") or request is not None or approval is not None
    if not executable:
        if required:
            raise DevtoolError("agent required")
        return None
    with transport(deployment.device) as run:
        scope = scope_for(run, settings)
        if not scope:
            if required:
                raise DevtoolError("agent unavailable")
            return None
        services = deployment.document["services"]
        project = settings["project"]
        if not services and getattr(deployment, "file_scope", None):
            if required:
                raise DevtoolError("file deployment cannot submit an agent request")
            guard_files(scope, project, deployment.file_scope)
            return None
        if project not in scope["projects"] and not any(
                s["container_name"] in scope["containers"] for s in services.values()):
            if required:
                raise DevtoolError("project not registered")
            return None
        targets, states = [], set()
        for service, spec in services.items():
            found = [(name, row) for name, row in scope.get("registry", {}).items()
                     if (row["project"], row["name"], row["service"]) ==
                     (project, spec["container_name"], service)]
            if len(found) != 1:
                raise DevtoolError("mixed or unconfirmed management scope")
            targets.append(validate_key(found[0][0]))
            states.add(found[0][1]["registration"])
        if states == {"UNMANAGED"} and not required:
            return None
        if len(states) != 1 or not states <= {"MANAGED", "MIGRATING", "UNMANAGED"}:
            raise DevtoolError("mixed or unknown management scope")
        if not targets or args.native_args or getattr(args, "since_start", False):
            raise DevtoolError("unsupported managed scope or native option")
        if args.action in ("ps", "logs"):
            for target in targets:
                op = "logs" if args.action == "logs" else "service"
                display(op, query(run, executable, op, target))
            return 0
        if states == {"UNMANAGED"} and args.action != "install":
            raise DevtoolError("enroll service before managed operation")
        validate_key(request)
        validate_digest(approval)
        existing = query(run, executable, "receipt", request)
        if existing.get("phase") == "unknown":
            if states == {"MIGRATING"}:
                raise DevtoolError("management transition in progress")
            ticket = query(run, executable, "approval", request)
        else:
            ticket = existing
        action = {"update": "upgrade", "rm": "remove"}.get(args.action, args.action)
        if len(targets) > 1:
            action += "-group"
        if (action not in ("install", "install-group", "upgrade", "upgrade-group", "start", "stop", "restart", "remove") or ticket.get("approval") != approval or ticket.get("action") != action
                or sorted(ticket.get("members") or [ticket["target"]]) != sorted(targets)):
            raise DevtoolError("approval does not match requested scope")
        return display("submit", query(run, executable, "submit", request, approval))


def scope_for(run, settings):
    executable = settings.get("agent")
    if not executable:
        return
    path = shlex.quote(executable)
    enrollment = settings.get("agent_enrollment")
    # A root-owned parent provides a persistent namespace independent of
    # the executable. The enrollment directory survives agent maintenance.
    absent = "exit 1"
    if enrollment and not settings.get("agent_only"):
        marker = shlex.quote(enrollment)
        absent = ("test -x /etc && test ! -L /etc && "
                  "stat -c '%u:%a' /etc | grep -Eq '^0:[0-7][015][015]$' && "
                  f"test ! -e {marker} && test ! -L {marker} && echo never-enrolled")
    probe = run(f"if test -e {path} || test -L {path}; then {path} services; else {absent}; fi")
    if probe.returncode or len(probe.stdout) > 65536:
        raise DevtoolError("deployment agent scope unavailable")
    if enrollment and not settings.get("agent_only") and probe.stdout.strip() == "never-enrolled":
        return
    try:
        row = json.loads(probe.stdout)
        projects, containers = row["data"]["projects"], row["data"]["containers"]
        if row["ok"] is not True or not all(isinstance(items, list) and
                all(isinstance(name, str) and name for name in items) for items in (projects, containers)):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise DevtoolError("invalid deployment agent scope") from None
    return row["data"]


def guard_files(scope, project, expected):
    """File tasks have no selected service. Check every instance in the project."""
    names = set(expected.values())
    registry = scope.get("registry", {})
    if not isinstance(registry, dict) or not all(isinstance(r, dict) for r in registry.values()):
        raise DevtoolError("invalid agent registry")
    rows = [r for r in registry.values() if r.get("project") == project or r.get("name") in names]
    if not rows and project not in scope["projects"] and names.isdisjoint(scope["containers"]):
        return
    if (project not in scope["projects"] or not names.issubset(scope["containers"])
            or len(rows) != len(expected) or len(names) != len(expected)
            or any(sum((r.get("project"), r.get("service"), r.get("name"), r.get("registration"))
                       == (project, service, name, "UNMANAGED") for r in rows) != 1
                   for service, name in expected.items())):
        raise DevtoolError("file deployment requires a fully unmanaged project")


def guard_direct(run, settings, services, *, remove_image=False, file_scope=None):
    scope = scope_for(run, settings)
    if not scope:
        return
    if file_scope and not services and not remove_image and not settings.get("agent_only"):
        return guard_files(scope, settings["project"], file_scope)
    projects, containers = scope["projects"], scope["containers"]
    if not remove_image and services and all(
            sum((row.get("name"), row.get("service"), row.get("project"), row.get("registration")) ==
                (spec.get("container_name"), name, settings["project"], "UNMANAGED")
                for row in scope.get("registry", {}).values()) == 1 for name,spec in services.items()):
        return
    if (settings["project"] in projects or (remove_image and projects)
            or any(service.get("container_name") in containers for service in services.values())):
        raise DevtoolError("target registered with deployment agent, use deploy agent")
