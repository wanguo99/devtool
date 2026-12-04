"""Project naming prefixes; only the remote workdir has engine semantics."""
from pathlib import PurePosixPath
import re

from ..model import DevtoolError, SENSITIVE, text
from .schema import mapping


def parse_prefixes(data):
    if "remote_workspace" in data:
        raise DevtoolError("configure the remote workdir with prefixes.workdir")
    result = {}
    for name, value in mapping(data.get("prefixes", {}), "prefixes").items():
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or SENSITIVE.search(name):
            raise DevtoolError(f"invalid non-secret prefix name: {name!r}")
        value = text(value, "prefixes." + name)
        if any(c in value for c in "\r\n"):
            raise DevtoolError(f"invalid prefix value: {name}")
        if name == "workdir":
            path = PurePosixPath(value)
            if not path.is_absolute() or value.startswith("//") or ".." in path.parts:
                raise DevtoolError("prefixes.workdir must be an absolute remote directory without parent traversal")
            value = str(path)
        result[name] = value
    return result
