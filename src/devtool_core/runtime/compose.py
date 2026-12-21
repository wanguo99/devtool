"""Render a scoped Compose document. Keep shell scripts as single arguments."""
import ipaddress
import re

from ..model import DevtoolError, NAME, strings

SHELL = ["/bin/sh", "-ec"]
RESERVED = {"build", "pull_policy", "extends", "deploy", "profiles", "env_file", "volumes_from",
            "provider", "develop", "post_start", "pre_stop", "label_file", "cgroup_parent",
            "labels", "image", "command", "entrypoint", "depends_on", "links", "external_links",
            "configs", "secrets", "ipc", "pid"}


def resources(settings, device):
    known = strings(device.get("known_networks", []), "known_networks")
    try:
        subnets = [ipaddress.ip_network(item) for item in known]
        for section in ("networks", "volumes"):
            for key, row in settings.get(section, {}).items():
                if (not re.fullmatch("[A-Za-z0-9_][A-Za-z0-9_.-]*", key) or not isinstance(row, dict)):
                    raise DevtoolError("invalid resource key or declaration")
                if section == "networks" and row.get("external") is True:
                    if (set(row) != {"external", "name"} or not isinstance(row["name"], str)
                            or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]*", row["name"])
                            or row["name"] in {"host", "bridge", "none"}):
                        raise DevtoolError("expected a named external network")
                    continue
                if {"name", "external", "labels"}.intersection(row):
                    raise DevtoolError("expected project-local resources")
                for item in row.get("ipam", {}).get("config", []):
                    net = ipaddress.ip_network(item["subnet"])
                    if any(net.overlaps(old) for old in subnets):
                        raise DevtoolError("overlapping deployment networks")
                    subnets.append(net)
    except DevtoolError:
        raise
    except (TypeError, ValueError, AttributeError, KeyError):
        raise DevtoolError("invalid network declaration") from None


def mount(value, settings, files, used):
    parts = value.split(":")
    if len(parts) not in (2, 3) or not parts[1].startswith("/") or len(parts) == 3 and parts[2] not in ("rw", "ro"):
        raise DevtoolError("invalid volume")
    source, dest = parts[:2]
    if source in settings.get("volumes", {}):
        used["volumes"].add(source)
    elif (len(parts) == 3 and "data_root" in settings and
          re.fullmatch(re.escape(settings["data_root"]) + r"(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*", source)):
        return {"type": "bind", "source": source, "target": dest, "read_only": parts[2] == "ro",
                "bind": {"create_host_path": False}}
    elif source.startswith("./secrets/") and source[2:] in files and parts[2:] == ["ro"]:
        used["files"].add(source[2:])
    elif (len(parts) == 3 and source == dest and re.fullmatch(r"/dev(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)+", source)
          and source.split("/")[2] not in {"shm", "mqueue", "pts"}):
        return {"type": "bind", "source": source, "target": dest, "read_only": parts[2] == "ro",
                "bind": {"create_host_path": False}}
    else:
        raise DevtoolError("unsafe or undeclared mount")
    return value


def compose(settings, device, services, files, images=None):
    """Use logical image keys for offline planning, local image references when provided."""
    resources(settings, device)
    doc = {"name": settings["project"], "services": {}}
    used = {"networks": set(), "volumes": set(), "files": set()}
    checks = {}
    for key, service in services.items():
        row = dict(service["container"])
        if RESERVED.intersection(row):
            raise DevtoolError(f"unsupported container directive for {key}")
        env = row.get("environment", {})
        if not isinstance(env, dict) or not all(NAME.fullmatch(k) for k in env):
            raise DevtoolError(f"expected explicit environment table for {key}")
        mode, networks = row.get("network_mode"), row.get("networks")
        if mode is not None:
            if networks or not (mode == "none" or mode == "host" and device.get("allow_host_network") is True):
                raise DevtoolError("unsupported network mode")
        elif not networks or not isinstance(networks, (dict, list)) or any(
                not isinstance(n, str) or n not in settings.get("networks", {}) for n in networks):
            raise DevtoolError("implicit or undeclared network")
        else:
            used["networks"].update(networks)
        if "volumes" in row:
            row["volumes"] = [mount(v, settings, files, used) for v in strings(row["volumes"], "volumes")]
        image = service["image"]
        if images is not None:
            image = images.get(image)
            if not isinstance(image, str) or not re.fullmatch(r"[a-z0-9][A-Za-z0-9./_:-]*", image):
                raise DevtoolError(f"missing verified image identity for {key}")
        row.update(image=image, pull_policy="never", entrypoint=SHELL,
                   command=[service["command"].replace("$", "$$")])
        if "check" in service:
            if "healthcheck" in row:
                raise DevtoolError("check conflicts with container.healthcheck")
            checks[key] = [*SHELL, service["check"]]
            row["healthcheck"] = {"test": ["CMD", *SHELL, service["check"].replace("$", "$$")],
                                  "start_period": "10s", "start_interval": "1s",
                                  "interval": "5s", "timeout": "4s", "retries": 20}
        elif "healthcheck" in row and row["healthcheck"] != {"disable": True}:
            raise DevtoolError("define the check on the service")
        for dep in service["dependencies"]:
            if services[dep].get("oneshot"):
                condition = "service_completed_successfully"
            elif "check" in services[dep]:
                condition = "service_healthy"
            else:
                raise DevtoolError(f"dependency {dep} needs a readiness check")
            row.setdefault("depends_on", {})[dep] = {"condition": condition}
        doc["services"][key] = row
    for section in ("networks", "volumes"):
        if used[section]:
            doc[section] = {k: settings[section][k] for k in sorted(used[section])}
    return doc, checks, {k: files[k] for k in sorted(used["files"])}
