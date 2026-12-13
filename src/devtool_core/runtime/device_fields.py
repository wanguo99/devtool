"""Shared device field syntax for project input and sealed declarations."""
import re

from ..model import DevtoolError, SENSITIVE, strings

PATH = r"[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z_][A-Za-z0-9_-]*|\[[0-9]{1,5}\])*"
REFERENCE = re.compile(r"\{\{device\.(" + PATH + r")(?:@([1-9][0-9]{0,8}))?\}\}")


def _field(path):
    if (not isinstance(path, str) or not re.fullmatch(PATH, path)
            or re.split(r"[.\[]", path)[0] in {"password", "host", "port", "host_key"}):
        raise DevtoolError("invalid or reserved device field")
    return path


def private_field(spec):
    if isinstance(spec, str):
        return _field(spec), None
    if isinstance(spec, dict) and spec.keys() == {"from", "select"}:
        return _field(spec["from"]), _field(spec["select"])
    raise DevtoolError("expected a field or a selected private record")


def validate_fields(declaration):
    fields = strings(declaration.get("public", []), "device.public")
    public = set(fields)
    files = declaration.get("files", {})
    if len(public) != len(fields) or not isinstance(files, dict):
        raise DevtoolError("invalid device input declaration")
    private = set()
    for name, spec in files.items():
        if not re.fullmatch(r"secrets/[a-zA-Z0-9_][a-zA-Z0-9_.-]*", name):
            raise DevtoolError("device files must be direct children of secrets/")
        private.add(private_field(spec)[0])
    for path in public:
        _field(path)
        if SENSITIVE.search(path) or any(path == p or path.startswith((p + ".", p + "[")) for p in private):
            raise DevtoolError("private field cannot be made public")
    return public
