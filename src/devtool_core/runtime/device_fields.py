"""Resolve explicitly published scalar fields separately from private files."""
import ipaddress
import json
import re

from ..model import NAME, SENSITIVE, DevtoolError

PATH = r"device(?:\.[A-Za-z_][A-Za-z0-9_-]*(?:\[[0-9]{1,5}\])*)+"
PRIVATE_ID = re.compile(r"(?:^|[.])(?:sim|imsi|iccid|msisdn|subscriber|initial_sqn)(?:[.\[]|$)", re.I)
RESERVED = {"host", "host_key", "port", "password"}


def field(data, path):
    if not isinstance(path, str) or not re.fullmatch(PATH, path):
        raise DevtoolError("invalid device path")
    parts = re.findall(r"[A-Za-z_][A-Za-z0-9_-]*|\[[0-9]+\]", path)
    if parts[1] in RESERVED:
        raise DevtoolError("reserved connection field")
    value = data
    try:
        for part in parts:
            if part.startswith("["):
                if not isinstance(value, list):
                    raise TypeError
                value = value[int(part[1:-1])]
            else:
                value = value[part]
    except (IndexError, KeyError, TypeError):
        raise DevtoolError("missing device field") from None
    return value


def bindings(data):
    deployment = data["deployment"]
    files, private = {}, set()
    for name, spec in deployment.get("files", {}).items():
        if not re.fullmatch(r"secrets/[a-zA-Z0-9_][a-zA-Z0-9_.-]*", name):
            raise DevtoolError("private files must be direct children of secrets/")
        if isinstance(spec, dict) and spec.keys() == {"from", "select"}:
            record = field(data, spec["from"])
            selector = field(data, spec["select"])
            if not isinstance(record, dict) or not isinstance(selector, str) or selector not in record:
                raise DevtoolError("invalid private record selection")
            value = record[selector]
            private.update(spec.values())
        else:
            value = field(data, spec)
            private.add(spec)
        try:
            files[name] = json.dumps(value, allow_nan=False).encode()
        except (TypeError, ValueError):
            raise DevtoolError("invalid private binding") from None

    public = {}
    for name, ref in deployment.get("public", {}).items():
        if not NAME.fullmatch(name) or SENSITIVE.search(name) or not isinstance(ref, str):
            raise DevtoolError("invalid public binding")
        path, suffix, offset = ref.partition("@")
        if SENSITIVE.search(path) or PRIVATE_ID.search(path) or any(path == p or path.startswith((p + ".", p + "[")) for p in private):
            raise DevtoolError("private field cannot be published")
        value = deployment["runtime_profile"] if path == "deployment.runtime_profile" else field(data, path)
        if type(value) not in (str, int, bool) or any(c in str(value) for c in ("\0", "\r", "\n", "$", "{{")):
            raise DevtoolError(f"invalid scalar for {name}")
        if suffix:
            try:
                if not re.fullmatch("[1-9][0-9]{0,8}", offset):
                    raise ValueError
                network = ipaddress.ip_network(str(value))
                value = network[int(offset)]
                if network.version == 4 and value == network.broadcast_address:
                    raise ValueError
            except (ValueError, IndexError):
                raise DevtoolError(f"invalid address offset for {name}") from None
        public[name] = str(value).lower() if isinstance(value, bool) else str(value)
    return public, files


def private_values(device, declarations):
    """Only values of private records and credentials need log masking."""
    def leaves(value, private=False):
        if isinstance(value, dict):
            for key, item in value.items():
                yield from leaves(item, private or SENSITIVE.search(key) or PRIVATE_ID.search(key)
                                  or key in {"host", "host_key"})
        elif isinstance(value, list):
            for item in value:
                yield from leaves(item, private)
        elif private and value is not None and str(value):
            yield str(value)

    secrets = set(leaves(device))
    if isinstance(device.get("host"), str):
        secrets.add(device["host"].partition("@")[2])
    for spec in declarations.values():
        for path in spec.values() if isinstance(spec, dict) else [spec]:
            secrets.update(leaves(field({"device": device}, path), True))
    return secrets - {""}
