"""Bind only selected, explicitly public leaf values to a managed task graph."""
from __future__ import annotations

import ipaddress
import json
import re

from ..runtime.device_fields import REFERENCE, private_field, validate_fields
from ..model import DevtoolError


def _resolve(device, profile, path):
    head, *parts = re.findall(r"[A-Za-z_][A-Za-z0-9_-]*|\[[0-9]+\]", path)
    if head in device and head in profile:
        raise DevtoolError(f"ambiguous device field {path}")
    try:
        value = (device if head in device else profile)[head]
        for part in parts:
            if part.startswith("["):
                if not isinstance(value, list):
                    raise TypeError
                value = value[int(part[1:-1])]
            else:
                value = value[part]
        return value
    except (KeyError, TypeError, IndexError):
        raise DevtoolError(f"missing or invalid device field {path}") from None


def _walk(item, substitute):
    if isinstance(item, str):
        return substitute(item)
    if isinstance(item, list):
        return [_walk(value, substitute) for value in item]
    if isinstance(item, dict):
        return {key: _walk(value, substitute) for key, value in item.items()}
    return item


def validate_references(declaration):
    public = validate_fields(declaration)

    def check(value):
        for ref in REFERENCE.finditer(value):
            if ref[1] not in public:
                raise DevtoolError("undeclared device reference")
        rest = REFERENCE.sub("", value)
        if "{{" in rest or "}}" in rest:
            raise DevtoolError("invalid managed placeholder")
        return value

    for key in ("tasks", "networks", "volumes"):
        _walk(declaration.get(key, {}), check)


def bind(declaration, device, profiles):
    key = declaration["profile"]
    if key not in profiles:
        raise DevtoolError(f"device has no profile for {key}")
    profile = profiles[key]
    validate_references(declaration)
    values = {}
    for field in declaration.get("public", []):
        value = _resolve(device, profile, field)
        if type(value) not in (str, int, bool) or any(c in str(value) for c in ("\0", "\r", "\n", "$", "{{", "}}")):
            raise DevtoolError(f"expected safe scalar for device field {field}")
        values[field] = str(value) if type(value) is not bool else str(value).lower()
    files = {}
    try:
        for name, field in declaration.get("files", {}).items():
            path, selector = private_field(field)
            value = _resolve(device, profile, path)
            if selector is not None:
                selected = _resolve(device, profile, selector)
                if not isinstance(value, dict) or not isinstance(selected, str) or selected not in value:
                    raise DevtoolError("invalid private record selection")
                value = value[selected]
            files[name] = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    except (TypeError, ValueError, RecursionError):
        raise DevtoolError("invalid private device binding") from None
    def resolve(match):
        value = values[match[1]]
        if match[2] is None:
            return value
        try:
            network = ipaddress.ip_network(value)
            address = network[int(match[2])]
            if network.version == 4 and address == network.broadcast_address:
                raise ValueError
            return str(address)
        except (ValueError, IndexError):
            raise DevtoolError(f"invalid network offset on {match[1]}") from None

    resolved = {key: _walk(declaration.get(key, {}), lambda s: REFERENCE.sub(resolve, s))
                for key in ("tasks", "networks", "volumes")}
    return resolved, files
