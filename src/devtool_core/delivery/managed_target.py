"""Standalone, single-request Compose transaction worker (SSH stdin only)."""
import base64
import contextlib
import copy
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import uuid


OWNER = "devtool.managed.owner"
GEN = "devtool.managed.revision"
COMPOSE = "com.docker.compose."
SHA = re.compile(r"[0-9a-f]{64}")
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
REVIEW = {"clean", "clean-images", "clean-cache", "cancel-transfer", "recover", "restore-retired"}


class Rejected(Exception):
    """Safe diagnostic. Never propagate command output or private inputs."""


def require(ok, reason):
    if not ok:
        raise Rejected(reason)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def secure(folder):
    require(folder.resolve() == folder and folder != Path("/"), "Unsafe target directory")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
            "Private directory required")


@contextlib.contextmanager
def atomic_output(file):
    secure(file.parent)
    fd, name = tempfile.mkstemp(dir=file.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, file)
        handle = os.open(file.parent, os.O_DIRECTORY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)
    finally:
        Path(name).unlink(missing_ok=True)


def publish(file, data):
    with atomic_output(file) as stream:
        stream.write(data)


def checksum(path):
    require(path.resolve() == path and path.is_file(), "Regular file required")
    with path.open("rb") as stream:
        sha = hashlib.sha256()
        for piece in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(piece)
        return sha.hexdigest()


def missing_resource(kind, name, result):
    """Match a single Docker inspect miss for this exact kind and name."""
    if result.returncode != 1 or result.stdout.strip() not in (b"", b"[]"):
        return False
    messages = {f"No such {kind}: {name}"}
    if kind == "network":
        messages.add(f"network {name} not found")
    elif kind == "volume":
        messages.add(f"get {name}: no such volume")
    return result.stderr.strip() in {
        (prefix + message).encode() for prefix in ("Error response from daemon: ", "Error: ")
        for message in messages
    }


def command(args, *, missing=False, timeout=180):
    result = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout)
    if missing:
        kind, name = args[1], args[3]
        if missing_resource(kind, name, result):
            return None
        require(not result.returncode and result.stdout.strip(), f"Target {kind} inspection failed")
    if result.returncode < 0:
        raise InterruptedError("Unknown command outcome")
    require(not result.returncode, "Target operation failed")
    return result.stdout.decode(errors="replace")


def inspect(kind, name):
    raw = command(["docker", kind, "inspect", name], missing=True)
    if raw is not None:
        obj, = json.loads(raw)
        return obj


def inventory(kind):
    args = ["docker", kind, "ls", "--quiet", "--no-trunc"]
    if kind == "container":
        args.append("--all")
    return [inspect(kind, key) for key in command(args).split()]


def cpus(value):
    result = set()
    for group in value.split(","):
        parts = group.split("-")
        require(len(parts) <= 2 and all(x.isdecimal() for x in parts), "Invalid CPU set")
        first, last = int(parts[0]), int(parts[-1])
        require(0 <= first <= last < 1048576, "Invalid CPU range")
        result.update(range(first, last + 1))
    return result


def subnets(compose):
    result = []
    for row in compose.get("networks", {}).values():
        ranges = row.get("ipam", {}).get("config")
        require(row.get("driver", "bridge") == "bridge" and ranges, "Explicit bridge subnet required")
        for item in ranges:
            net = ipaddress.ip_network(item["subnet"])
            require(not any(old.overlaps(net) for old in result), "Overlapping project networks")
            result.append(net)
    return result


def device_directory(mount, spec, *, online):
    source, dest, mode = mount.split(":") if mount.count(":") == 2 else ("", "", "")
    path = Path(source)
    require(source.startswith("/dev/") and source == dest and source == str(path)
            and len(path.parts) > 2 and all(NAME.fullmatch(p) for p in path.parts[2:])
            and path.parts[2] not in ("shm", "mqueue", "pts") and mode in ("rw", "ro"),
            "Unsafe device directory")
    for operation in ("deploy", "start", "update", "rollback", "recover", "restore-retired"):
        require(spec.get("required", {}).get(operation), "Device directory requires explicit grants")
    if online:
        require(path.is_dir() and path.resolve(strict=True) == path, "Missing or linked device directory")
    return {"type": "bind", "source": source, "target": dest, "read_only": mode == "ro",
            "bind": {"create_host_path": False}}


def check_system_slice(reserved):
    """Verify the exact parent used when a login has narrower CPU affinity."""
    try:
        require(not any(os.environ.get(k) for k in ("DOCKER_HOST", "DOCKER_CONTEXT")),
                "CPU check requires the default local daemon")
        endpoint = command(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"]).strip()
        require(endpoint == "unix:///var/run/docker.sock", "Unverified Docker endpoint")
        socket = Path("/var/run/docker.sock").lstat()
        require(stat.S_ISSOCK(socket.st_mode) and socket.st_uid == 0, "Unverified Docker socket")
        info = json.loads(command(["docker", "info", "--format", "{{json .}}"]))
        options = info.get("SecurityOptions")
        require(info.get("CgroupDriver") == "systemd" and str(info.get("CgroupVersion")) == "2"
                and isinstance(options, list) and options and all(isinstance(x, str) for x in options)
                and "rootless" not in str(options).lower() and info.get("CPUSet", True) is True,
                "Unverified container CPU isolation")
        parent = Path("/sys/fs/cgroup/system.slice")
        require(parent.resolve(strict=True) == parent and "cpuset" in (parent / "cgroup.controllers").read_text().split(),
                "Missing cpuset controller")
        effective = cpus((parent / "cpuset.cpus.effective").read_text().strip())
        require(reserved <= effective, "CPU set unavailable in container parent")
    except (OSError, TypeError, ValueError, AttributeError, RuntimeError, subprocess.SubprocessError):
        raise Rejected("Cannot verify container CPU availability") from None


def check_placement(container, assignment):
    """Verify a running container's actual sibling scope after activation."""
    try:
        require(container["HostConfig"].get("CgroupParent") == "system.slice"
                and cpus(container["HostConfig"]["CpusetCpus"]) == cpus(assignment),
                "Container CPU binding changed")
        pid = container["State"]["Pid"]
        identity = container["Id"]
        require(type(pid) is int and pid > 0 and SHA.fullmatch(identity), "Invalid container process")
        scope = "/system.slice/docker-" + identity + ".scope"
        require(Path(f"/proc/{pid}/cgroup").read_text().strip() == "0::" + scope, "Unexpected container scope")
        file = Path("/sys/fs/cgroup" + scope) / "cpuset.cpus.effective"
        require(cpus(file.read_text().strip()) == cpus(assignment), "Effective CPU set differs")
    except (OSError, TypeError, KeyError, ValueError):
        raise Rejected("Cannot verify container placement") from None


def requested_cpus(compose):
    return {cpu for row in compose["services"].values() if row.get("cpuset")
            for cpu in cpus(row["cpuset"])}


def preflight(spec, owned):
    compose = spec["compose"]
    reserved = requested_cpus(compose)
    for row in compose["services"].values():
        for mount in row.get("volumes", []):
            if mount.startswith("/dev/"):
                device_directory(mount, spec, online=True)
        for device in row.get("devices", []):
            require(Path(device.split(":")[0]).exists(), "Required device absent")
    if not reserved <= os.sched_getaffinity(0):
        check_system_slice(reserved)
    for container in inventory("container"):
        if container["Id"] not in owned:
            used = container["HostConfig"].get("CpusetCpus")
            require(not used or not reserved.intersection(cpus(used)), "CPU reservation conflicts")
    requested = subnets(compose)
    if not requested:
        return
    external = [ipaddress.ip_network(n) for n in spec.get("known_networks", [])]
    own_bridges = set()
    for network in inventory("network"):
        if network["Id"] in owned:
            own_bridges.add(network.get("Options", {}).get("com.docker.network.bridge.name")
                            or "br-" + network["Id"][:12])
        else:
            external.extend(ipaddress.ip_network(c["Subnet"]) for c in network["IPAM"].get("Config") or []
                            if c.get("Subnet"))
    for af in {str(net.version) for net in requested}:
        routes = json.loads(command(["ip", "-j", "-" + af, "route", "show", "table", "all"]))
        for route in routes:
            dst = route.get("dst", "default")
            if dst != "default" and route.get("dev") not in own_bridges:
                external.append(ipaddress.ip_network(dst, strict=False))
    require(not any(a.overlaps(b) for a in requested for b in external), "Subnet reservation conflicts")


def validate(spec):
    require(SHA.fullmatch(spec["manifest_sha256"]), "Missing approved release identity")
    doc = spec["compose"]
    require(not set(doc) - {"services", "volumes", "networks"}, "Unsupported Compose section")
    require(doc["services"] and set(spec.get("checks", {})) <= doc["services"].keys()
            and set(spec.get("oneshot", [])) <= doc["services"].keys(), "Invalid service references")
    for names in spec.get("required", {}).values():
        require(isinstance(names, list) and all(isinstance(x, str) and x for x in names), "Invalid grants")
    for check in spec.get("checks", {}).values():
        require(isinstance(check, list) and check and all(isinstance(x, str) for x in check), "Invalid check")
    for section in ("volumes", "networks"):
        for key, row in doc.get(section, {}).items():
            require(NAME.fullmatch(key) and not {"name", "external", "labels"}.intersection(row or {}),
                    "Only private named resources are supported")
    subnets(doc)
    names = set()
    for key, row in doc["services"].items():
        name = row["container_name"]
        require(NAME.fullmatch(key) and NAME.fullmatch(name) and name not in names, "Invalid container name")
        names.add(name)
        require(re.fullmatch(r"sha256:[a-f0-9]{64}", row["image"]), "Use exact image config IDs")
        forbidden = {"cgroup_parent", "build", "pull_policy", "extends", "deploy", "profiles", "env_file", "volumes_from",
                     "provider", "develop", "post_start", "pre_stop", "label_file"}
        require(not forbidden.intersection(row), "Unsupported service directive")
        mode = row.get("network_mode")
        if mode:
            require(not row.get("networks") and (mode == "none" or mode == "host" and spec.get("allow_host_network") is True),
                    "Unsupported network mode")
        else:
            require(row.get("networks") and set(row["networks"]) <= doc.get("networks", {}).keys(),
                    "Implicit or undeclared network")
        for mount in row.get("volumes", ()):
            require(isinstance(mount, str), "Only explicit volume strings are supported")
            source, _, dest = mount.partition(":")
            if source.startswith("/dev/"):
                device_directory(mount, spec, online=False)
            elif source.startswith("./data/"):
                require(all(NAME.fullmatch(item) for item in source[2:].split("/"))
                        and dest.startswith("/") and dest.endswith((":ro", ":rw")), "Invalid data mount")
            elif source.startswith("./"):
                require(source.startswith("./secrets/") and ".." not in Path(source).parts and dest.endswith(":ro"),
                        "Only read-only private mounts are supported")
            else:
                require(source in doc.get("volumes", {}) and dest.startswith("/"), "Unmanaged volume")


def grant(spec, operation, grants):
    require(set(spec.get("required", {}).get(operation, ())) <= set(grants), "Required authorization missing")


def planned(compose, project):
    for key, service in compose["services"].items():
        yield "container", key, service["container_name"]
    for kind in ("network", "volume"):
        for key in compose.get(kind + "s", {}):
            yield kind, key, project + "_" + key


def volume_identity(volume):
    return digest({k: volume[k] for k in ("Name", "CreatedAt", "Mountpoint", "Labels")})


def data_identity(root, spec):
    """Track bind directories, allowing application-managed changes to their contents."""
    paths = {root / "data"}
    for service in spec["compose"]["services"].values():
        for mount in service.get("volumes", []):
            if mount.startswith("./data/"):
                path = root / mount.split(":", 1)[0]
                while path != root:
                    paths.add(path)
                    path = path.parent
    result = {}
    for path in paths:
        require(path.resolve() == path, "Unsafe data directory")
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        require(stat.S_ISDIR(info.st_mode), "Data directory expected")
        result[str(path.relative_to(root))] = [info.st_dev, info.st_ino, info.st_uid, info.st_gid]
    return result


def owned_objects(record, project, owner, *, partial=False, generations=()):
    # A label alone cannot demonstrate ownership of a recorded object.
    result, states = {}, {}
    for kind, key, name in planned(record["spec"]["compose"], project):
        actual = inspect(kind, name)
        if not actual and partial:
            continue
        require(actual and actual["Name"].lstrip("/") == name, "Missing managed object")
        labels = actual["Config"]["Labels"] if kind == "container" else actual["Labels"]
        role = COMPOSE + ("service" if kind == "container" else kind)
        require(labels and labels.get(OWNER) == owner and labels.get(COMPOSE + "project") == project
                and labels.get(role) == key, "Unowned object")
        if kind == "container":
            require(labels.get(GEN) in (record["request_id"], *generations), "Container generation differs")
            if not partial:
                require(actual["Image"] == record["ids"][key], "Image identity changed")
            state = actual["State"]
            if key in record["spec"].get("oneshot", []):
                states[key] = "done" if state["Status"] == "exited" and state["ExitCode"] == 0 else "invalid"
            elif state["Running"]:
                states[key] = state.get("Health", {}).get("Status", "healthy")
            else:
                states[key] = "stopped"
        identity = actual["Id"] if kind != "volume" else volume_identity(actual)
        result[kind + ":" + key] = identity
    return result, states


def check_state(record, project, owner, *, expected=None):
    resources, states = owned_objects(record, project, owner)
    require(resources == record["resources"], "Object identity changed")
    rest = set(states.values()) - {"done"}
    observed = "READY" if rest <= {"healthy"} else "STOPPED" if rest == {"stopped"} else "UNKNOWN"
    if expected:
        require(observed == expected, "Observed state does not match ledger")
    return observed


def stable_shape(spec):
    compose = spec["compose"]
    return (sorted(planned(compose, "")), compose.get("networks"), compose.get("volumes"))


def effective(spec):
    # The approved manifest identifies a batch, not a running configuration.
    return digest({key: value for key, value in spec.items() if key != "manifest_sha256"})


def stateless(record):
    """Do not infer migration compatibility from unchanged volume identities."""
    compose = record["spec"]["compose"]
    if compose.get("volumes"):
        return False
    for row in compose["services"].values():
        if row.get("privileged") or row.get("devices") or any(
                not mount.startswith("./secrets/") for mount in row.get("volumes", ())):
            return False
    for image in set(record["ids"].values()):
        info = inspect("image", image)
        if not info or not isinstance(info.get("Config"), dict) or info["Config"].get("Volumes"):
            return False
    return True


def validate_private(spec, files):
    require(isinstance(files, dict), "Invalid private binding")
    for name in files:
        require(isinstance(name, str) and re.fullmatch(r"secrets/[a-zA-Z0-9_][a-zA-Z0-9_.-]*", name),
                "Unsafe private file path")
    for row in spec["compose"]["services"].values():
        for mount in row.get("volumes", []):
            if mount.startswith("./secrets/"):
                require(mount[2:].split(":")[0] in files, "Missing private mount")


def private_hashes(files):
    return {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}


def private_inputs(request):
    hashes = request["private_sha256"]
    validate_private(request["spec"], hashes)
    require(all(isinstance(value, str) and SHA.fullmatch(value) for value in hashes.values()),
            "Invalid private binding")
    if request["phase"] != "activate":
        require("files" not in request, "Private files require activation")
        return
    supplied = request.get("files")
    require(isinstance(supplied, dict) and supplied.keys() == hashes.keys(), "Private inputs differ")
    try:
        files = {name: base64.b64decode(data, validate=True) for name, data in supplied.items()}
    except (ValueError, TypeError):
        raise Rejected("Invalid private inputs") from None
    require(private_hashes(files) == hashes, "Private inputs differ from the delivery request")
    return files


def private_record(record):
    return {name: value for name, value in record["files"].items() if name.startswith("secrets/")}


def compose_command(folder, project):
    return ["docker", "compose", "--env-file", "/dev/null", "--project-name", project,
            "--file", str(folder / "compose.json")]


def escape(value):
    if isinstance(value, str):
        return value.replace("$", "$$")
    if isinstance(value, dict):
        return {key: escape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [escape(item) for item in value]
    return value


def compose_file(folder, record, project, owner):
    doc = copy.deepcopy(record["spec"]["compose"])
    reserved = requested_cpus(doc)
    if not reserved <= os.sched_getaffinity(0):
        check_system_slice(reserved)
        record["system_slice"] = True
        for row in doc["services"].values():
            if row.get("cpuset"):
                row["cgroup_parent"] = "system.slice"
    for section in ("networks", "volumes"):
        for key, row in doc.get(section, {}).items():
            doc[section][key] = {**(row or {}), "labels": {OWNER: owner}}
    for key, row in doc["services"].items():
        row["image"] = record["ids"][key]
        row["labels"] = {**row.get("labels", {}), OWNER: owner, GEN: record["request_id"]}
        for i, mount in enumerate(row.get("volumes", [])):
            if mount.startswith("/dev/"):
                row["volumes"][i] = device_directory(mount, record["spec"], online=True)
            elif mount.startswith("./data/"):
                source, destination = mount.split(":", 1)
                path = folder.parent.parent / source
                require(path.resolve() == path, "Unsafe data directory")
                require(not path.exists() or path.is_dir(), "Data directory expected")
                row["volumes"][i] = str(path) + ":" + destination
            elif mount.startswith("./"):
                path = folder / mount.split(":")[0]
                require(path.resolve() == path and path.is_file(), "Missing private mount")
    publish(folder / "compose.json", json.dumps(escape(doc)).encode())
    command([*compose_command(folder, project), "config", "--quiet"])
    record["files"] = {str(f.relative_to(folder)): checksum(f) for f in folder.rglob("*") if f.is_file()}


def verify_files(folder, record):
    for name, wanted in record["files"].items():
        require(checksum(folder / name) == wanted, "Instance files changed")
    for identity in set(record["ids"].values()):
        info = inspect("image", identity)
        require(info and info["Id"] == identity, "Missing imported image")


def start(folder, record, project, owner):
    verify_files(folder, record)
    reserved = requested_cpus(record["spec"]["compose"])
    if record.get("system_slice"):
        check_system_slice(reserved)
    else:
        require(reserved <= os.sched_getaffinity(0), "Existing release has no verified CPU parent")
    # Rendering an online candidate must not create application data.
    for row in record["spec"]["compose"]["services"].values():
        for mount in row.get("volumes", ()):
            if mount.startswith("./data/"):
                path = folder.parent.parent / mount.split(":", 1)[0]
                require(path.resolve() == path, "Unsafe data directory")
                if not path.exists():
                    secure(path)
                require(path.is_dir(), "Data directory expected")
    command([*compose_command(folder, project), "up", "-d", "--no-build", "--pull", "never",
             "--wait", "--wait-timeout", "120"], timeout=240)
    resources, states = owned_objects(record, project, owner)
    require(set(states.values()) <= {"done", "healthy"}, "Service not ready")
    if record.get("system_slice"):
        for key, row in record["spec"]["compose"]["services"].items():
            if row.get("cpuset") and states[key] != "done":
                check_placement(inspect("container", resources["container:" + key]), row["cpuset"])
    for key, argv in record["spec"].get("checks", {}).items():
        command(["docker", "exec", resources["container:" + key], *argv])
    record["resources"] = resources


def stop(resources):
    for key, identity in resources.items():
        if key.startswith("container:") and inspect("container", identity)["State"]["Running"]:
            command(["docker", "stop", identity])


def remove(resources):
    for kind in ("container", "network"):
        for key, identity in resources.items():
            if key.startswith(kind + ":"):
                command(["docker", kind, "rm", identity])


def check_archive(entries):
    for path, (sha, size) in entries.items():
        require(SHA.fullmatch(sha) and isinstance(size, int) and size >= 0, "Invalid image member")
        require(path in ("manifest.json", "index.json", "oci-layout", "repositories") or path == "blobs/sha256/" + sha,
                "Unsafe image member")


def stamp(info):
    require(stat.S_ISREG(info.st_mode), "Regular cache file required")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def verify_cached(path, sha, size):
    info = path.lstat()
    before = stamp(info)
    require(info.st_size == size and checksum(path) == sha and stamp(path.lstat()) == before, "Corrupt image cache")
    return before


def cached_files(root, images):
    """Request each missing byte sequence once, even across multiple layouts."""
    seen, missing, size, verified = {}, {}, 0, {}
    for key, archive in images.items():
        check_archive(archive["entries"])
        for path, (sha, length) in archive["entries"].items():
            if sha in seen:
                require(seen[sha] == length, "Inconsistent image member size")
                continue
            seen[sha] = length
            file = root / "cache" / sha
            if file.exists():
                verified[sha] = verify_cached(file, sha, length)
            else:
                missing.setdefault(key, []).append(path)
                size += length
    return missing, size, verified


def valid_cache_root(value):
    return (isinstance(value, str) and re.fullmatch(r"/[a-zA-Z0-9_./-]+", value)
            and value == str(Path(value)) and ".." not in Path(value).parts and not value.startswith("//"))


@contextlib.contextmanager
def source_file(directory, name, *, private=False):
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        # An image already imported at the source might have no cached bytes.
        require(not private, "Missing retired ledger")
        yield None
        return
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
            and not info.st_mode & (0o077 if private else 0o022), "Unsafe cache source file")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        require(os.path.samestat(info, os.fstat(fd)), "Cache source changed")
        yield stream


@contextlib.contextmanager
def retired_cache(value, root, project):
    """Open only the retired ledger and its private cache under the target-user lock."""
    source = Path(value)
    require(not source.is_relative_to(root) and not root.is_relative_to(source)
            and source.resolve() == source, "Cache source must be an independent instance")
    with contextlib.ExitStack() as stack:
        def directory(name, parent=None):
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            require(info.st_uid == os.getuid() and not info.st_mode & 0o077, "Private cache source required")
            return fd

        try:
            base = directory(source)
            with source_file(base, "ledger.json", private=True) as stream:
                doc = json.load(stream)
            require(doc["schema"] == 1 and doc["root"] == value and doc["project"] != project
                    and re.fullmatch(r"[a-z0-9][a-z0-9_-]*", doc["project"])
                    and re.fullmatch(r"[0-9a-f]{32}", doc["owner"]) and doc["state"] == "RETIRED"
                    and all(doc.get(k) is None for k in ("current", "staged", "pending", "transfer", "failed")),
                    "Expected an idle retired cache source")
            blobs = doc["retired"]["blobs"]
            require(all(isinstance(group, list) and all(SHA.fullmatch(sha) for sha in group)
                        for group in blobs.values()), "Invalid retired image inventory")
            cache = directory("cache", base)
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            raise Rejected("Invalid retired cache source") from None
        yield cache, {sha for group in blobs.values() for sha in group}


def seed_cache(root, source, archives, missing):
    """Publish independent files. An interruption leaves the full transfer reserved."""
    directory, allowed = source
    remaining, reused = {}, 0
    for key, paths in missing.items():
        for path in paths:
            sha, size = archives[key]["entries"][path]
            with source_file(directory, sha) if sha in allowed else contextlib.nullcontext() as stream:
                if stream is None:
                    remaining.setdefault(key, []).append(path)
                    continue
                require(os.fstat(stream.fileno()).st_size == size, "Cache source size differs")
                with atomic_output(root / "cache" / sha) as output:
                    digest = hashlib.sha256()
                    while piece := stream.read(1024 * 1024):
                        digest.update(piece)
                        output.write(piece)
                    require(output.tell() == size and digest.hexdigest() == sha, "Cache source digest differs")
                reused += size
    return remaining, reused


def promote(root, request_id, archives, missing):
    for key, paths in missing.items():
        for path in paths:
            sha, size = archives[key]["entries"][path]
            src = root / "incoming" / request_id / key[7:] / path
            require(src.stat().st_size == size and checksum(src) == sha, "Transferred image member differs")
            os.replace(src, root / "cache" / sha)


def imported(config, archive):
    result = inspect("image", archive["tag"])
    if result:
        require(result["Id"] in (config, archive["index"]), "Image tag in use")
        return result["Id"]


def stream_image(cache, entries, verified, pipe):
    block = 1024 * 1024
    with tarfile.open(fileobj=pipe, mode="w|", bufsize=block, copybufsize=block) as output:
        for name, (sha, size) in entries.items():
            path = cache / sha
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as source:
                require(stamp(os.fstat(fd)) == verified[sha], "Image cache changed")
                member = tarfile.TarInfo(name)
                member.size = size
                member.mode = 0o600
                output.addfile(member, source)
                require(stamp(os.fstat(fd)) == stamp(path.lstat()) == verified[sha], "Image cache changed")


def import_image(cache, entries, verified):
    try:
        with subprocess.Popen(["docker", "image", "load"], stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
            timer = threading.Timer(1200, proc.kill)
            timer.start()
            try:
                with proc.stdin:
                    stream_image(cache, entries, verified, proc.stdin)
                require(proc.wait() == 0, "Image import failed")
            except BaseException:
                if proc.poll() is None:
                    proc.kill()
                raise
            finally:
                timer.cancel()
    except OSError:
        raise Rejected("Image import failed") from None


def load(root, key, archive, verified):
    if not imported(key, archive):
        # Cache hits were hashed during this activation. Verify newly promoted
        # members at their final paths before exposing any bytes to Docker.
        cache = root / "cache"
        for sha, size in archive["entries"].values():
            path = cache / sha
            if sha not in verified:
                verified[sha] = verify_cached(path, sha, size)
            info = path.lstat()
            require(info.st_size == size and stamp(info) == verified[sha], "Image cache changed")
        require(not imported(key, archive), "Image tag allocated concurrently")
        import_image(cache, archive["entries"], verified)
    result = imported(key, archive)
    require(result, "Image identity not found after load")
    return result


def storage_roots(info, spec):
    declared = spec.get("docker_storage")
    storage = Path(info["DockerRootDir"]).resolve(strict=True)
    require(storage.is_dir(), "Invalid Docker root")
    if spec.get("docker_root"):
        require(storage == Path(spec["docker_root"]).resolve(strict=True), "Docker storage changed")
    if not declared:
        return [storage]
    types = [v for k, v in info.get("DriverStatus") or [] if k == "driver-type"]
    driver = info["Driver"]
    if types == ["io.containerd.snapshotter.v1"] and driver in ("overlayfs", "native"):
        kind = types[0]
    elif not types and driver in ("overlay2", "vfs"):
        kind = "classic"
    else:
        raise Rejected("Unsupported Docker store")
    require(declared["schema"] == 1 and declared["daemon_id"] == info["ID"]
            and declared["driver"] == driver and declared["driver_type"] == kind
            and declared["containerd_commit"] == (info.get("ContainerdCommit") or {}).get("ID", "")
            and Path(declared["docker_root"]).resolve(strict=True) == storage,
            "Docker storage declaration differs from live daemon")
    paths = []
    for name in declared["storage_roots"]:
        path = Path(name)
        require(path.is_absolute() and ".." not in path.parts and path.is_dir(), "Invalid storage path")
        resolved = path.resolve(strict=True)
        require(resolved != Path("/"), "Dedicated storage directory required")
        paths.append(resolved)
    require(storage in paths, "Docker root missing from declaration")
    extra = declared["containerd_root"]
    if kind == "classic":
        require(extra is None, "Unexpected auxiliary root")
    else:
        require(extra and Path(extra).is_absolute() and Path(extra).resolve(strict=True) in paths,
                "Container storage root missing")
    return paths


def capacity(root, spec, missing_bytes, archives):
    info = json.loads(command(["docker", "info", "--format", "{{json .}}"]))
    roots = storage_roots(info, spec)
    # Only missing cache entries need staging. Docker still needs import and expansion space.
    sizes = [sum(size for _, size in image["entries"].values()) for image in archives.values()]
    floor = max(0, spec.get("min_free_bytes", 0))
    staging = missing_bytes + floor
    engine = sum(sizes) + sum(item.get("allocation", 0) for item in archives.values())
    while not root.exists():
        root = root.parent
    for path in roots:
        same = path.stat().st_dev == root.stat().st_dev
        require(shutil.disk_usage(path).free >= engine + (staging if same else floor),
                "Insufficient image storage capacity")
    require(shutil.disk_usage(root).free >= staging, "Insufficient instance capacity")
    return {"storage": "declared-roots" if spec.get("docker_storage") else "docker-root-only",
            "staging_bytes": staging, "image_bytes": engine}


class Transaction:
    def __init__(self, root, project, state):
        self.root = root
        self.project = project
        self.state = state
        self.owner = state["owner"]
        self.current = state.get("current")
        self.rev = state["revision"]

    def write(self, **changes):
        self.state.update(changes)
        publish(self.root / "ledger.json", json.dumps(self.state, sort_keys=True).encode())
        self.current = self.state.get("current")

    def finish(self, status, **changes):
        self.write(state=status, revision=uuid.uuid4().hex, pending=None, **changes)
        return self.status()

    def directory(self, record):
        return self.root / "generations" / record["request_id"]

    def status(self):
        doc = self.state
        result = {key: doc[key] for key in ("revision", "state")}
        pending = doc.get("pending") or {}
        result["pending"] = pending.get("operation")
        if pending.get("phase"):
            result.update(pending_phase=pending["phase"], pending_request=pending["candidate"]["request_id"])
        result["transfer"] = (doc.get("transfer") or {}).get("request_id")
        if doc.get("failed"):
            result["failed"] = doc["failed"]["request_id"]
        for key in ("current", "previous", "staged", "retired"):
            record = doc.get(key)
            result[key] = record["spec"]["manifest_sha256"] if record else None
        result["observed_state"] = "UNKNOWN"
        if self.current:
            try:
                result["observed_state"] = check_state(self.current, self.project, self.owner)
            except Rejected:
                pass
        return result

    def verify(self, state=None):
        require(self.current, "No current instance")
        check_state(self.current, self.project, self.owner, expected=state)

    def vacant(self, spec, retained=None):
        for kind, key, name in planned(spec["compose"], self.project):
            item = inspect(kind, name)
            if kind == "volume" and retained is not None:
                require("volume:" + key in retained, "Missing volume receipt")
                expected = retained["volume:" + key]
                if expected is not None:
                    require(item and item["Name"] == name and (item.get("Labels") or {}).get(OWNER) == self.owner
                            and volume_identity(item) == expected, "Retained volume changed")
                    continue
            require(item is None, "Name already in use")
        for kind in ("container", "network"):
            require(not any((obj.get("Config", obj).get("Labels") or {}).get(COMPOSE + "project") == self.project
                            for obj in inventory(kind)), "Existing project detected")

    def guard(self, request):
        if request.get("expected_revision") is not None:
            require(request["expected_revision"] == self.rev, "Target revision changed")
        require(not self.state.get("pending"), "Inspect status and recover interrupted operation")

    def update_state(self, spec, hashes, grants):
        state = self.state["state"]
        require(state in ("STOPPED", "READY"), "Update requires READY or STOPPED. Inspect status")
        self.verify(state)
        previous = self.current["spec"]
        grant(previous, "update", grants)
        require(stable_shape(spec) == stable_shape(previous), "Topology differs")
        verify_files(self.directory(self.current), self.current)
        for row in previous["compose"]["services"].values():
            for mount in row.get("volumes", ()):
                if mount.startswith("./data/"):
                    path = self.root / mount.split(":", 1)[0]
                    require(path.resolve() == path and path.is_dir(), "Missing application data directory")
        unchanged = effective(previous) == effective(spec) and private_record(self.current) == hashes
        if state == "READY" and not unchanged:
            for declaration in (previous, spec):
                for operation in ("stop", "start", "rollback", "recover"):
                    grant(declaration, operation, grants)
        return unchanged

    def baseline(self):
        return dict(state=self.state["state"], generation=self.current["request_id"],
                    resources=self.current["resources"], data=data_identity(self.root, self.current["spec"]))

    def transition(self, pending, phase):
        pending["phase"] = phase
        self.write(transfer=None, pending=pending, revision=uuid.uuid4().hex)

    def switch(self, pending):
        """Only a definite failure permits a bounded attempt to restore service."""
        old, candidate = self.current, pending["candidate"]
        pending.update(original=self.baseline(), original_revision=self.rev)
        self.transition(pending, "stopping")
        try:
            stop(old["resources"])
            self.verify("STOPPED")
            self.transition(pending, "starting")
            start(self.directory(candidate), candidate, self.project, self.owner)
            for key, identity in old["resources"].items():
                if not key.startswith("container:"):
                    require(candidate["resources"].get(key) == identity, "Shared resource replaced")
            check_state(candidate, self.project, self.owner, expected="READY")
        except Rejected as failure:
            # Timeouts, interruptions and unknown outcomes bypass this path.
            if pending["phase"] == "starting":
                require(stateless(old) and stateless(candidate),
                        "Update failed with possible persistent changes. Review data before recovery")
            resources = self.inspect_pending()
            verify_files(self.directory(old), old)
            preflight(old["spec"], set(resources.values()))
            capacity(self.root, old["spec"], 0, {})
            self.transition(pending, "restoring")
            if resources != old["resources"]:
                stop(resources)
            start(self.directory(old), old, self.project, self.owner)
            self.finish("READY")
            raise Rejected("Update failed. Restored READY release " + old["spec"]["manifest_sha256"]) from failure

    def delivery(self, request):
        spec, op = request["spec"], request["operation"]
        key = request["request_id"]
        require(re.fullmatch("[a-zA-Z0-9_-]{1,96}", key), "Invalid request ID")
        validate(spec)
        grant(spec, op, request["grants"])
        partial = request["partial"]
        require(type(partial) is bool and (not partial or op == "update"), "Invalid update scope")
        files = private_inputs(request)
        hashes = request["private_sha256"]
        completed = key in self.state.get("completed", {})
        if partial and not completed:
            require(self.current and private_record(self.current) == hashes,
                    "Partial update cannot change private inputs")
        if request["phase"] == "check":
            # Read-only hint. A completed ID may be replayed even after a
            # revision change; only a matching full signature can accept it.
            if not completed:
                self.guard(request)
                reserved = self.state.get("transfer")
                require(not reserved or (reserved["request_id"] == key and reserved["revision"] == self.rev),
                        "Another transfer is reserved")
                if op == "deploy":
                    require(self.state["state"] == "EMPTY", "Fresh installation requires an empty instance")
                else:
                    require(self.state["state"] in ("READY", "STOPPED"),
                            "Update requires READY or STOPPED. Inspect status")
            return {"request_id": key, "revision": self.rev}
        result = {"request_id": key, "requested": spec["manifest_sha256"], "before": self.state["state"]}
        signature = digest([op, spec, request["images"], partial, hashes])
        if completed:
            require(signature == self.state["completed"][key], "Request ID previously used")
            return {**self.status(), **result, "replayed": True}
        self.guard(request)
        reserved = self.state.get("transfer")
        if reserved:
            require(reserved["request_id"] == key and reserved["signature"] == signature
                    and reserved["revision"] == self.rev, "Another transfer is reserved")
        unchanged = False
        if op == "deploy":
            require(self.state["state"] == "EMPTY", "Fresh installation requires an empty instance")
            failed = self.state.get("failed")
            if failed:
                require(failed["signature"] == signature, "Retry requires identical deployment inputs")
            require(data_identity(self.root, spec) == (failed["data"] if failed else {}),
                    "Unexpected deployment data or changed directory")
            self.vacant(spec, failed["volumes"] if failed else None)
        else:
            unchanged = self.update_state(spec, hashes, request["grants"])
        base = self.current or {}
        preflight(spec, set(base.get("resources", {}).values()))
        services = spec["compose"]["services"]
        desired = {row["image"] for row in services.values()}
        retained = base.get("imported", {})
        archives = request["images"]
        require(archives.keys() <= desired <= archives.keys() | retained.keys(), "Incomplete image selection")
        require(partial or archives.keys() == desired, "Full delivery requires every image")
        if partial:
            old_services = base["spec"]["compose"]["services"]
            require(all(row["image"] in archives or row["image"] == old_services[name]["image"]
                        for name, row in services.items()), "Partial update changed an omitted service image")
        for image, archive in archives.items():
            require(re.fullmatch("sha256:[a-f0-9]{64}", image), "Invalid image key")
            check_archive(archive["entries"])
            require(not archive["tag"].startswith("-"), "Unsafe image tag")
        if unchanged:
            require(not reserved and request["phase"] in ("prepare", "probe"), "Unexpected update reservation")
            measured = capacity(self.root, spec, 0, {})
            if request["phase"] == "prepare":
                require(not self.directory(request).exists(), "Previously used request")
                self.state.setdefault("completed", {})[key] = signature
                self.write()
            return {**self.status(), **result, "unchanged": True, "stopped_for_update": False, "capacity": measured, "blob_bytes": 0}
        # Already verified current image IDs can be reused even when a new
        # batch gives the same config digest a different transport tag.
        needed = {k: a for k, a in archives.items() if k not in retained}
        absent = {k: a for k, a in needed.items() if not imported(k, a)}
        missing, size, verified = cached_files(self.root, absent)
        measured = capacity(self.root, spec, size, absent)
        result.update(capacity=measured, revision=self.rev, blob_bytes=size)
        if request["phase"] == "probe":
            return result
        if request["phase"] == "prepare":
            source = request.get("cache_from") if not reserved else None
            with retired_cache(source, self.root, self.project) if source else contextlib.nullcontext() as donor:
                if not reserved:
                    require(not (self.root / "incoming" / key).exists() and not self.directory(request).exists(),
                            "Previously reserved request")
                    reserved = dict(request_id=key, revision=self.rev, signature=signature, missing=missing)
                    if op == "update":
                        reserved["original"] = self.baseline()
                    self.write(transfer=reserved)
                elif op == "update":
                    require(reserved.get("original") == self.baseline(), "Update baseline changed")
                    if reserved["missing"] != missing:
                        reserved = dict(reserved, missing=missing)
                        self.write(transfer=reserved)
                for path in ("cache", "incoming/" + key):
                    secure(self.root / path)
                if donor:
                    remaining, reused = seed_cache(self.root, donor, archives, missing)
                    reserved = dict(reserved, missing=remaining, cache_from_bytes=reused)
                    self.write(transfer=reserved)
                for name in reserved["missing"]:
                    secure(self.root / "incoming" / key / name[7:])
            return {**result, "missing": reserved["missing"]}
        require(request["phase"] == "activate" and reserved, "Expected matching transfer")
        if op == "update":
            require(reserved.get("original") == self.baseline(), "Update baseline changed")
        promote(self.root, key, archives, reserved["missing"])
        bindings = base.get("blobs", {})
        blobs = {k: (sorted({row[0] for row in archives[k]["entries"].values()})
                     if k in needed else bindings[k]) for k in desired}
        record = {"spec": spec, "request_id": key, "blobs": blobs}
        folder = self.directory(record)
        secure(folder)
        for name, data in files.items():
            publish(folder / name, data)
        pending = dict(operation=op, candidate=record, signature=signature)
        if op == "deploy":
            self.write(transfer=None, pending=pending)
        try:
            imported_ids = {k: retained[k] for k in desired - needed.keys()}
            for config, archive in needed.items():
                identity = load(self.root, config, archive, verified)
                imported_ids[config] = identity
                if config in absent:
                    self.state.setdefault("tags", {})[archive["tag"]] = identity
                    self.write()
            record.update(imported=imported_ids, ids={k: imported_ids[v["image"]] for k, v in services.items()})
            compose_file(folder, record, self.project, self.owner)
            require(private_record(record) == hashes, "Private files changed")
            if op == "deploy":
                self.write()
                start(folder, record, self.project, self.owner)
        except Exception:
            if op == "deploy":
                pending["retained"] = self.install_bindings(spec, self.inspect_pending())
                self.write()
            raise
        if op == "deploy":
            changes = dict(current=record, failed=None)
            status = "READY"
        else:
            # Imports and rendering may take time. Recheck just before the
            # first disruptive action, while still holding the target lock.
            verify_files(folder, record)
            preflight(spec, set(base["resources"].values()))
            self.update_state(spec, hashes, request["grants"])
            require(reserved["original"] == self.baseline(), "Update baseline changed")
            require(json.loads((self.root / "ledger.json").read_bytes()) == self.state, "Update reservation changed")
            if self.state["state"] == "READY":
                self.switch(pending)
                status, changes = "READY", dict(current=record, previous=base)
            else:
                status, changes = "STAGED", dict(staged=record)
        self.state.setdefault("completed", {})[key] = signature
        receipt = self.finish(status, transfer=None, **changes)
        if "cache_from_bytes" in reserved:
            receipt["cache_from_bytes"] = reserved["cache_from_bytes"]
        return {**result, **receipt, "unchanged": False, "stopped_for_update": result["before"] == "READY"}

    def install_bindings(self, spec, objects):
        # An explicit null denotes a planned volume not created before the failure.
        volumes = {"volume:" + key: objects.get("volume:" + key) for key in spec["compose"].get("volumes", {})}
        bindings = {"volumes": volumes, "data": data_identity(self.root, spec)}
        previous = self.state.get("failed")
        if previous:
            for kind, current in bindings.items():
                require(all(v is None or current.get(k) == v for k, v in previous[kind].items()),
                        "Retained state changed")
        return bindings

    def inspect_pending(self):
        pending = self.state.get("pending")
        require(pending, "No pending action")
        record = pending.get("candidate") or self.current
        require(record, "Pending action needs manual inspection")
        generations = (self.current["request_id"],) if self.current else ()
        resources, _ = owned_objects(record, self.project, self.owner, partial=True, generations=generations)
        for key, identity in resources.items():
            if self.current and (not key.startswith("container:") or self.current == record):
                require(self.current["resources"][key] == identity, "Resource replaced")
        if pending["operation"] == "update":
            original = pending["original"]
            require(original["generation"] == self.current["request_id"], "Original generation changed")
            for key, identity in original["resources"].items():
                if not key.startswith("container:") or pending["phase"] == "stopping":
                    require(resources.get(key) == identity, "Original resource missing or replaced")
                elif key in resources:
                    obj = inspect("container", resources[key])
                    generation = obj["Config"]["Labels"][GEN]
                    source = self.current if generation == original["generation"] else record
                    require(obj["Image"] == source["ids"][key.split(":", 1)[1]], "Unexpected image")
            data = data_identity(self.root, self.current["spec"])
            require(all(data.get(k) == v for k, v in original["data"].items()), "Original data path changed")
        return resources

    def review(self, operation):
        doc = self.state
        if operation == "cancel-transfer":
            require(doc.get("transfer"), "No transfer to cancel")
            return {"request_id": doc["transfer"]["request_id"]}
        require(not doc.get("transfer"), "Transfer reserved")
        if operation == "recover":
            if doc.get("pending"):
                pending = doc["pending"]
                objects = self.inspect_pending()
                plan = {"action": "settle", "objects": objects}
                if pending["operation"] == "deploy":
                    candidate = pending["candidate"]
                    bindings = self.install_bindings(candidate["spec"], objects)
                    require(pending.get("signature") and pending.get("retained") == bindings,
                            "Incomplete or changed initial deployment state")
                    plan.update(retry=candidate["request_id"], retain_data=digest(bindings["data"]))
                return plan
            require(doc.get("staged"), "No staged candidate")
            return {"action": "cancel-stage", "request_id": doc["staged"]["request_id"]}
        require(not doc.get("pending"), "Operation pending recovery")
        if operation == "clean":
            require(doc["state"] == "STOPPED", "Stop before retiring")
            self.verify("STOPPED")
            return {"objects": self.current["resources"], "retain_volumes": True}
        if operation == "restore-retired":
            require(doc["state"] == "RETIRED" and not self.current, "No retirement to restore")
            self.vacant(doc["retired"]["spec"], doc["retired"]["resources"])
            return {"restore": doc["retired"]["request_id"]}
        if operation == "clean-cache":
            cache = self.root / "cache"
            require(cache.resolve() == cache, "Unsafe cache path")
            retained = {sha for role in ("current", "previous", "staged", "retired") if doc.get(role)
                        for group in doc[role]["blobs"].values() for sha in group}
            return {"blobs": sorted(f.name for f in cache.glob("*")
                                    if SHA.fullmatch(f.name) and f.is_file() and not f.is_symlink()
                                    and f.name not in retained)}
        keep = {obj["Image"] for obj in inventory("container")}
        for role in ("current", "previous", "staged", "retired"):
            if doc.get(role):
                keep.update(doc[role]["ids"].values())
        return {"tags": {tag: identity for tag, identity in doc.get("tags", {}).items()
                         if identity not in keep and (inspect("image", tag) or {}).get("Id") == identity}}

    def reviewed(self, request):
        op = request["operation"]
        plan = self.review(op)
        sha = digest([self.owner, self.rev, op, plan])
        if not request["apply"]:
            return {"mode": "preview", "revision": self.rev, "plan_sha256": sha, **plan}
        require(request["expected_revision"] == self.rev, "Reviewed revision required")
        if self.current:
            grant(self.current["spec"], op, request["grants"])
        if op == "cancel-transfer":
            require(request["request_id"] == plan["request_id"], "Request differs from current transfer")
            self.write(transfer=None, revision=uuid.uuid4().hex)
            return self.status()
        require(request["plan_sha256"] == sha, "Reviewed plan required")
        if op == "recover":
            if plan["action"] == "cancel-stage":
                self.verify("STOPPED")
                return self.finish("STOPPED", staged=None)
            if self.current:
                grant(self.current["spec"], op, request["grants"])
            candidate = self.state["pending"].get("candidate")
            if candidate:
                grant(candidate["spec"], op, request["grants"])
            if self.state["pending"]["operation"] == "update":
                grant(candidate["spec"], "stop", request["grants"])
                grant(self.current["spec"], "start", request["grants"])
                verify_files(self.directory(self.current), self.current)
                preflight(self.current["spec"], set(plan["objects"].values()))
                capacity(self.root, self.current["spec"], 0, {})
            stop(plan["objects"])
            if not self.current:
                remove(plan["objects"])
                if "retry" in plan:
                    pending = self.state["pending"]
                    failed = dict(pending["retained"], request_id=plan["retry"], signature=pending["signature"])
                    return self.finish("EMPTY", failed=failed)
                return self.finish(self.state["state"])
            preflight(self.current["spec"], set(plan["objects"].values()))
            capacity(self.root, self.current["spec"], 0, {})
            start(self.directory(self.current), self.current, self.project, self.owner)
            return self.finish("READY", staged=None)
        if op == "clean":
            self.write(pending=dict(operation=op))
            remove(plan["objects"])
            return self.finish("RETIRED", current=None, retired=self.current)
        if op == "restore-retired":
            record = self.state["retired"]
            grant(record["spec"], op, request["grants"])
            preflight(record["spec"], set())
            capacity(self.root, record["spec"], 0, {})
            self.write(pending=dict(operation=op, candidate=record))
            start(self.directory(record), record, self.project, self.owner)
            return self.finish("READY", current=record, retired=None)
        if op == "clean-cache":
            cache = self.root / "cache"
            require(cache.resolve() == cache, "Unsafe cache")
            for name in plan["blobs"]:
                (cache / name).unlink()
        else:
            for tag, identity in plan["tags"].items():
                require(inspect("image", tag)["Id"] == identity, "Image changed")
                command(["docker", "image", "rm", tag])
                del self.state["tags"][tag]
        return self.finish(self.state["state"])

    def action(self, request):
        op = request["operation"]
        if op == "status":
            if self.current:
                grant(self.current["spec"], op, request["grants"])
            return self.status()
        if op in ("deploy", "update"):
            return self.delivery(request)
        if op in REVIEW:
            return self.reviewed(request)
        self.guard(request)
        require(not self.state.get("transfer"), "Transfer reserved")
        if op == "logs":
            grant(self.current["spec"], op, request["grants"])
            self.verify()
            verify_files(self.directory(self.current), self.current)
            require(1 <= request["tail"] <= 10000, "Invalid tail size")
            names = self.current["spec"]["compose"]["services"]
            key = request["service"]
            require(key is None or key in names, "Unknown service")
            text = command([*compose_command(self.directory(self.current), self.project), "logs",
                            "--no-color", "--tail", str(request["tail"]), *([key] if key else [])])
            return {"logs": self.redact(text)}
        require(op in ("start", "stop", "rollback"), "Unknown operation")
        state = self.state["state"]
        require(state in ("READY", "STOPPED") or state == "STAGED" and op == "start", "Invalid lifecycle state")
        self.verify("STOPPED" if state == "STAGED" else state)
        grant(self.current["spec"], op, request["grants"])
        if request["dry_run"]:
            return self.status()
        require(request.get("expected_revision") == self.rev, "Current revision required")
        if op == "stop":
            self.write(pending=dict(operation=op))
            stop(self.current["resources"])
            self.verify("STOPPED")
            return self.finish("STOPPED")
        candidate = self.state.get("staged") or self.current
        if op == "rollback":
            candidate = self.state.get("previous")
            require(candidate, "No previous release")
        grant(candidate["spec"], op, request["grants"])
        if op == "rollback" and state == "STOPPED":
            return self.finish("STAGED", staged=candidate)
        preflight(candidate["spec"], set(self.current["resources"].values()))
        capacity(self.root, candidate["spec"], 0, {})
        self.write(pending=dict(operation=op, candidate=candidate))
        start(self.directory(candidate), candidate, self.project, self.owner)
        previous = self.current if self.current != candidate else self.state.get("previous")
        return self.finish("READY", current=candidate, previous=previous, staged=None)

    def redact(self, text):
        def values(value):
            if isinstance(value, dict):
                for item in value.values():
                    yield from values(item)
            elif isinstance(value, list):
                for item in value:
                    yield from values(item)
            else:
                yield str(value)
        for file in (self.directory(self.current) / "secrets").glob("*"):
            content = file.read_text()
            try:
                secrets = values(json.loads(content))
            except ValueError:
                secrets = content.splitlines()
            for secret in secrets:
                if secret:
                    text = text.replace(secret, "[redacted]")
        return text


def execute(request):
    root = Path(request["root"])
    project = request["project"]
    require(re.fullmatch("[a-z0-9][a-z0-9_-]*", project), "Invalid project")
    require(root.is_absolute() and root.resolve() == root and root != Path("/"), "Unsafe instance root")
    if "cache_from" in request:
        require(request["operation"] == "deploy" and valid_cache_root(request["cache_from"]),
                "Invalid deployment cache source")
    require(not request["apply"] or request["operation"] in REVIEW and not request["dry_run"], "Invalid apply")
    # Serialize reservations and resource inspection across controllers for this user.
    with contextlib.ExitStack() as stack:
        handle = os.open(Path.home(), os.O_DIRECTORY)
        stack.callback(os.close, handle)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Rejected("Target busy") from None
        ledger = root / "ledger.json"
        if root.exists():
            secure(root)
        if ledger.exists():
            require(ledger.resolve() == ledger and ledger.is_file(), "Unsafe ledger")
            state = json.loads(ledger.read_bytes())
            require(state["schema"] == 1 and state["project"] == project and state["root"] == str(root),
                    "Instance ledger differs")
        else:
            require(not root.exists() or not any(root.iterdir()), "Unknown instance directory")
            state = dict(project=project, root=str(root), revision="absent", state="EMPTY",
                         owner=uuid.uuid4().hex, schema=1)
        return Transaction(root, project, state).action(request)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        print(json.dumps({"result": execute(json.load(sys.stdin.buffer))}))
    except Rejected as error:
        print(json.dumps({"error": str(error)}))
    except Exception:
        print(json.dumps({"error": "Target operation incomplete; inspect status before retrying"}))
