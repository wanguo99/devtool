"""Only a same-directory baseline can supply missing fields."""
import tomllib
from .model import DevtoolError


def read(path):
    if path.is_symlink() or not path.is_file() or path.resolve() != path:
        raise DevtoolError(f"expected regular configuration file: {path}")
    try:
        return tomllib.loads(path.read_text(encoding="utf8"))
    except (tomllib.TOMLDecodeError, UnicodeError) as exc:
        raise DevtoolError(f"invalid TOML in {path}") from exc


def merge(base, entry, prefix=""):
    for key, value in entry.items():
        if key not in base:
            base[key] = value
        elif isinstance(base[key], dict) and isinstance(value, dict):
            merge(base[key], value, prefix + key + ".")
        else:
            raise DevtoolError(f"duplicate field {prefix}{key}")


def load_entry(path):
    entry = read(path)
    expected = f"{path.parent.name}-baseline.toml"
    if path.name == expected or entry.pop("include", None) != expected:
        raise DevtoolError(f"{path.name}: expected include = \"{expected}\"")
    base = read(path.with_name(expected))
    if "include" in base:
        raise DevtoolError(f"{expected}: nested include")
    merge(base, entry)
    return base
