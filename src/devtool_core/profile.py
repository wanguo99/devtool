"""Shared TOML project profile reader and single-file transfer encoding."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path

from .model import DevtoolError


CONFIG = "devtool.toml"
LOCAL_CONFIG = ".devtool.toml"


@dataclass(frozen=True)
class Profile:
    path: Path
    document: dict
    sources: dict[Path, bytes]


def _check_values(value, label):
    if isinstance(value, dict):
        for key, member in value.items():
            _check_values(member, f"{label}.{key}")
    elif isinstance(value, list):
        for index, member in enumerate(value):
            _check_values(member, f"{label}[{index}]")
    elif not isinstance(value, (str, bool, int, float)) or isinstance(value, float) and not math.isfinite(value):
        raise DevtoolError(f"unsupported TOML configuration value at {label}")


def _read_toml(path):
    # Bundle consumers can still run on Python 3.10 without reading a profile.
    try:
        from tomllib import TOMLDecodeError, loads
    except ModuleNotFoundError as error:
        raise DevtoolError("Reading a TOML configuration requires Python 3.11 or newer") from error

    if path.suffix.lower() != ".toml":
        raise DevtoolError("configuration must be a TOML file")
    try:
        raw = path.read_bytes()
        data = loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, TOMLDecodeError) as error:
        raise DevtoolError(f"cannot read TOML configuration {path}: {error}") from error
    _check_values(data, str(path))
    return raw, data


def _merge(base, overlay):
    result = dict(base)
    for key, value in overlay.items():
        inherited = result.get(key)
        result[key] = _merge(inherited, value) if isinstance(inherited, dict) and isinstance(value, dict) else value
    return result


def read_profile(path: Path, *, root: Path | None = None) -> Profile:
    path = path.resolve()
    root = (root or path.parent).resolve()
    current = path
    layers = []
    sources = {}
    while current not in sources:
        raw, data = _read_toml(current)
        sources[current] = raw
        include = data.pop("include", None)
        layers.append(data)
        if include is None:
            break
        if not isinstance(include, str) or not include or Path(include).is_absolute() or any(ch in include for ch in "\0\r\n"):
            raise DevtoolError(f"{current}: include must be a relative TOML file")
        parent = (current.parent / include).resolve()
        if not parent.is_relative_to(root):
            raise DevtoolError(f"{current}: include must name a TOML file inside {root}")
        current = parent
    else:
        chain = " -> ".join(str(member) for member in (*sources, current))
        raise DevtoolError(f"circular TOML include: {chain}")
    document = {}
    for layer in reversed(layers):
        document = _merge(document, layer)
    return Profile(path, document, dict(reversed(sources.items())))


def read_document(path: Path, *, root: Path | None = None) -> dict:
    return read_profile(path, root=root).document


def profile_digest(document: dict) -> str:
    """Include declaration order, which can affect task and source execution."""
    encoded = json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _toml_string(value):
    return json.dumps(value, ensure_ascii=False).replace(chr(127), r"\u007F")


def _toml_value(value):
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_toml_string(k)} = {_toml_value(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, str):
        return _toml_string(value)
    return json.dumps(value, allow_nan=False)


def encode_document(document: dict) -> bytes:
    """Encode a resolved profile without include paths for remote preparation."""
    return "".join(f"{_toml_string(k)} = {_toml_value(v)}\n" for k, v in document.items()).encode()
