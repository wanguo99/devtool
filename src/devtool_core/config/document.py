"""Strict JSON configuration decoding, shared by discovery, planning and help."""
from __future__ import annotations

import json
from pathlib import Path

from ..model import DevtoolError


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DevtoolError(f"duplicate configuration key {key!r}")
        result[key] = value
    return result


def invalid_constant(value):
    raise DevtoolError(f"invalid JSON constant {value}")


def read_document(path: Path) -> dict:
    if path.suffix.lower() != ".json":
        raise DevtoolError("configuration must be a JSON file")
    with path.open(encoding="utf-8") as stream:
        data = json.load(stream, object_pairs_hook=unique_object, parse_constant=invalid_constant)
    if not isinstance(data, dict):
        raise DevtoolError("configuration must be a JSON object")
    return data
