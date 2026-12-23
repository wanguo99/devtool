"""Static TOML profile resolution for the engine and offline packaging tools."""
import re
import tomllib


def read(path):
    if path.is_symlink() or not path.is_file() or path.resolve() != path.absolute():
        raise ValueError(f"expected regular configuration file: {path}")
    try:
        return tomllib.loads(path.read_text(encoding="utf8"))
    except (tomllib.TOMLDecodeError, UnicodeError) as exc:
        raise ValueError(f"invalid TOML in {path}") from exc


def combine(base, entry, prefix="", *, override=False):
    for key, value in entry.items():
        if key not in base:
            base[key] = value
        elif isinstance(base[key], dict) and isinstance(value, dict):
            combine(base[key], value, prefix + key + ".", override=override)
        elif override and type(base[key]) is type(value):
            base[key] = value
        else:
            raise ValueError(f"duplicate field or incompatible type: {prefix}{key}")


def layers(path):
    baseline = f"{path.parent.name}-baseline.toml"
    chain = {}
    while path.name != baseline:
        if path in chain:
            raise ValueError(f"cyclic include at {path.name}")
        entry = chain[path] = read(path)
        parent = entry.pop("include", None)
        if not isinstance(parent, str) or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*\.toml", parent):
            raise ValueError(f"{path.name}: expected include of a local profile")
        path = path.with_name(parent)
    base = read(path)
    if "include" in base or not chain:
        raise ValueError(f"{baseline}: invalid baseline include")
    return {path: base, **dict(reversed(chain.items()))}


def select(value, parameters, used):
    if isinstance(value, list):
        return [select(v, parameters, used) for v in value]
    if not isinstance(value, dict):
        return value
    if set(value) == {"select", "choices"}:
        name, choices = value["select"], value["choices"]
        if not isinstance(name, str) or not isinstance(choices, dict):
            raise ValueError("invalid parameter selector")
        option = parameters.get(name)
        if not isinstance(option, str) or option not in choices or not isinstance(choices[option], str):
            raise ValueError(f"missing or invalid option for {name}")
        used.add(name)
        return choices[option]
    return {k: select(v, parameters, used) for k, v in value.items()}


def resolve(path, *, with_baseline=False):
    (baseline, base), *entries = layers(path).items()
    entry = {}
    for _, fields in entries:
        omit = fields.pop("omit", [])
        if not isinstance(omit, list):
            raise ValueError("expected list of inherited fields")
        for key in omit:
            if not isinstance(key, str):
                raise ValueError("expected dotted field name")
            table = entry
            *parents, leaf = key.split(".")
            for part in parents:
                table = table.get(part) if isinstance(table, dict) else None
            if not isinstance(table, dict) or leaf not in table:
                raise ValueError(f"unknown inherited field {key}")
            del table[leaf]
        combine(entry, fields, override=True)
    parameters = entry.pop("parameters", {})
    if not isinstance(parameters, dict):
        raise ValueError("expected parameters table")
    used = set()
    entry = select(entry, parameters, used)
    if used != set(parameters):
        raise ValueError("unused profile parameter")
    combine(base, entry)
    return base if with_baseline else {"include": baseline.name, **entry}
