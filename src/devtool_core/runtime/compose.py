"""Docker Compose resource operations for explicitly named services and resources."""

import hashlib
import json
import subprocess
import sys

from . import external_environment, run_checked


def inspect(kind, reference, *, missing=False):
    if kind not in {"container", "image", "network", "volume"}:
        raise ValueError("Unsupported Docker resource kind")
    if not isinstance(reference, str) or not reference or reference.startswith("-"):
        raise ValueError("Invalid Docker resource reference")
    result = subprocess.run(
        ["docker", kind, "inspect", reference],
        text=True, capture_output=True, env=external_environment(),
    )
    if result.returncode:
        if missing and any(mark in result.stderr.lower() for mark in ("no such", "not found")):
            return None
        raise ValueError(f"Cannot inspect Docker {kind}: {reference}")
    rows = json.loads(result.stdout)
    if len(rows) != 1:
        raise ValueError(f"Ambiguous Docker {kind}: {reference}")
    return rows[0]


def resource_snapshot(kind, name, *, missing=False):
    """Pin the object selected in the current operation, independently of its labels."""
    item = inspect(kind, name, missing=missing)
    if item is None:
        return None
    exact = item.get("Name", "")
    if kind == "container":
        exact = exact.lstrip("/")
    if exact != name or not item.get("Id"):
        raise ValueError(f"Invalid Docker {kind} snapshot: {name}")
    return item


def removal_order(services):
    remaining = set(services)
    result = []
    while remaining:
        dependencies = {
            dependency for role in remaining for dependency in (services[role].get("depends_on") or {})
            if dependency != role
        }
        leaves = sorted(remaining - dependencies)
        if not leaves:
            raise ValueError("Cyclic service dependencies in Compose")
        result.extend(leaves)
        remaining.difference_update(leaves)
    return result


def stop_containers(names):
    """Stop the running containers selected by the project's declared names."""
    for name in names:
        actual = resource_snapshot("container", name, missing=True)
        if actual and actual["State"]["Running"]:
            run_checked(["docker", "container", "stop", actual["Id"]], stdout=sys.stderr)


def remove_containers(services, selection, *, stop=False, resume=False, removed=None):
    """Remove the exact containers from this plan after a fresh state check."""
    if selection.keys() - services.keys():
        raise ValueError("Cleanup selection contains undeclared services")
    order = removal_order(services)
    for role in order:
        if role not in selection:
            continue
        row = selection[role]
        name, object_id = row["name"], row["id"]
        actual = resource_snapshot("container", name, missing=resume)
        if actual is not None:
            if actual["Id"] != object_id:
                raise ValueError(f"Container changed during cleanup: {name}")
            if actual["State"]["Running"] and stop:
                run_checked(["docker", "container", "stop", "--time", "20", object_id], stdout=sys.stderr)
                actual = resource_snapshot("container", name)
            if actual["Id"] != object_id or actual["State"]["Running"]:
                raise ValueError(f"Stop the container before cleanup: {name}")
            run_checked(["docker", "container", "rm", object_id], stdout=sys.stderr)
            if resource_snapshot("container", name, missing=True):
                raise ValueError(f"Container removal not confirmed: {name}")
        if removed:
            removed(object_id)


def remove_network(name, object_id, *, resume=False):
    actual = resource_snapshot("network", name, missing=resume)
    if actual is None:
        return
    if actual["Id"] != object_id:
        raise ValueError(f"Network changed during cleanup: {name}")
    if actual.get("Containers"):
        raise ValueError(f"Network is still in use: {name}")
    run_checked(["docker", "network", "rm", object_id], stdout=sys.stderr)
    if resource_snapshot("network", name, missing=True):
        raise ValueError(f"Network removal not confirmed: {name}")


def restore_revision(path, previous, digest, *, stop, write, activate):
    """Restore a verified Compose revision and run the caller's readiness step."""
    if hashlib.sha256(previous).hexdigest() != digest:
        raise ValueError("Saved Compose differs from the recorded revision")
    stop()
    write(path, previous)
    return activate()
