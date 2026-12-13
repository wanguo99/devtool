"""Shared TOML project profile reader and single-file transfer encoding."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re

from .model import DevtoolError, PLACEHOLDER, identifier, strings, text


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


def _part_error(path, reason, name, candidates):
    from difflib import get_close_matches

    match = get_close_matches(name, candidates, n=1)
    hint = f" Did you mean {match[0]!r}?" if match else ""
    return DevtoolError(f"{path}: {reason} command part {name!r}.{hint}")


def _expand_command_parts(document, path, selected_parts):
    """Expand named argument lists after inheritance and before snapshotting."""
    parts = document.pop("command_parts", {})
    if not isinstance(parts, dict):
        raise DevtoolError("command_parts must be a table")
    for key, values in parts.items():
        identifier(key, "command part")
        strings(values, f"command_parts.{key}")
    used = set()

    def expand(command):
        if not isinstance(command, list):
            return command
        result = []
        for word in command:
            if isinstance(word, dict) and set(word) == {"part"}:
                name = identifier(word["part"], "command part")
                if name not in parts:
                    raise _part_error(path, "unknown", name, parts)
                used.add(name)
                result.extend(parts[name])
            else:
                result.append(word)
        return result

    def visit(node):
        for key, value in node.items():
            if isinstance(value, dict):
                visit(value)
            elif isinstance(value, list) and (key == "commands" or key.endswith("_commands")):
                node[key] = [expand(command) for command in value]

    commands = document.get("commands")
    if isinstance(commands, dict):
        for key, value in commands.items():
            commands[key] = expand(value)
    if isinstance(document.get("tasks"), dict):
        visit(document["tasks"])

    # A shared base can supply defaults for several different profiles.
    for name in selected_parts:
        if name not in used:
            raise _part_error(path, "unused", name, used)


def _source_modules(tasks, prefix):
    """Read source declarations without importing the full configuration loader."""
    if not isinstance(tasks, dict):
        return
    for name, task in tasks.items():
        if not isinstance(task, dict) or task.get("status") == "disabled":
            continue
        label = f"{prefix}.{name}"
        if any(field in task for field in ("source", "source_test_commands", "required_sources", "build_image_source")):
            yield name, task, label
        elif all(isinstance(value, dict) for value in task.values()):
            yield from _source_modules(task, label)


def _source_tests(task, source_path, label):
    commands = task.pop("source_test_commands")
    field = f"{label}.source_test_commands"
    if not isinstance(commands, list) or not commands:
        raise DevtoolError(f"{field} must be a nonempty list of argument arrays")
    marker = "{{source.path}}"
    resolved = []
    for index, command in enumerate(commands):
        argv = strings(command, f"{field}[{index}]")
        paths = [word for word in argv if marker in word]
        if not paths:
            raise DevtoolError(f"{field}[{index}] must reference {marker}")
        if any(".." in Path(word.partition(marker)[2]).parts for word in paths):
            raise DevtoolError(f"{field}[{index}] cannot traverse above {source_path!r}")
        resolved.append([word.replace(marker, source_path) for word in argv])
    if "test_commands" in task and task["test_commands"] != resolved:
        raise DevtoolError(f"{label}.test_commands conflicts with {field}: expected tests from "
                           f"{source_path!r}, got a separate test_commands override")
    task["test_commands"] = resolved


def source_order(name, dependencies):
    """Yield each source once in declared depth-first order, including the root."""
    seen, stack = set(), []

    def visit(key):
        if key in stack:
            raise DevtoolError("cyclic source dependencies: " + " -> ".join((*stack, key)))
        if key in seen:
            return
        stack.append(key)
        seen.add(key)
        yield key
        for dependency in dependencies(key):
            yield from visit(dependency)
        stack.pop()

    yield from visit(name)


def _require_dependencies(task, label, key, names):
    values = strings(task.setdefault(key, list(names)), f"{label}.{key}")
    missing = [name for name in names if name not in values]
    if missing:
        raise DevtoolError(f"{label}.{key} missing required {missing!r}, got {list(values)!r}")


def _bind_build_image(task, label, images):
    name = identifier(task.pop("build_image_source"), f"{label}.build_image_source")
    sources = images.get(name, [])
    if len(sources) != 1:
        raise DevtoolError(f"{label}.build_image_source expected one enabled Docker source {name!r}")
    url = text(sources[0].get("url"), f"{label}.build_image_source {name!r} URL")
    repository, sep, digest = url.rpartition("@")
    if not repository or not sep or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise DevtoolError(f"{label}.build_image_source {name!r} must be pinned by SHA-256")
    _require_dependencies(task, label, "download_dependencies", [name])
    if isinstance(task.get("image"), dict):
        image = task["image"]
        if image.get("base_image", url) != url:
            raise DevtoolError(f"{label}.image.base_image differs from the bound image")
        image["base_image"] = url
        return
    build = task.get("build", {})
    commands = task.get("build_commands", build.get("commands") if isinstance(build, dict) else None)
    marker = "{{source.image_digest}}"
    used = False
    if isinstance(commands, list):
        for index, command in enumerate(commands):
            if isinstance(command, list):
                argv = strings(command, f"{label}.build commands[{index}]")
                if any(marker in word for word in argv):
                    commands[index] = [word.replace(marker, digest) for word in argv]
                    used = True
    if not used:
        raise DevtoolError(f"{label}.build_image_source {name!r} requires {marker} in a build argument array")


def _resolve_source_bindings(document, path):
    """Expand references after all overlays, before fingerprinting or transfer."""
    modules = list(_source_modules(document.get("tasks"), f"{path}: tasks"))
    checkouts, images = {}, {}
    for name, task, label in modules:
        source = task.get("source")
        if isinstance(source, dict) and "url" in source and source.get("type", "git") == "git":
            checkouts.setdefault(name, []).append(source.get("path", "source/" + name))
        elif isinstance(source, dict) and source.get("type") == "docker":
            url = source.get("url")
            match = PLACEHOLDER.fullmatch(url) if isinstance(url, str) else None
            if match:
                key = match.group(1)
                parameters = document.get("parameters")
                parameter = parameters.get(key) if isinstance(parameters, dict) else None
                if (not isinstance(parameter, dict) or parameter.get("fixed") is not True
                        or "derive" in parameter or not isinstance(parameter.get("default"), str)
                        or "{{" in parameter["default"]):
                    raise DevtoolError(f"{label}.source.url requires a fixed string parameter {key!r}")
                source["url"] = text(parameter["default"], f"{label}.source.url")
            images.setdefault(name, []).append(source)

    for name, task, label in modules:
        source = task.get("source")
        if "required_sources" in task:
            names = strings(task.pop("required_sources"), f"{label}.required_sources")
            for required in names:
                if len(checkouts.get(required, [])) != 1:
                    raise DevtoolError(f"{label}.required_sources expected one enabled Git source {required!r}")
            if len(names) != len(set(names)) or name in names:
                raise DevtoolError(f"{label}.required_sources must contain distinct other sources")
            _require_dependencies(task, label, "source_dependencies", names)
        if "build_image_source" in task:
            _bind_build_image(task, label, images)
        if not isinstance(source, dict):
            if "source_test_commands" in task:
                raise DevtoolError(f"{label}.source_test_commands requires a source")
            continue
        if "ref" in source:
            ref = identifier(source["ref"], f"{label}.source.ref")
            matches = checkouts.get(ref, [])
            if len(matches) != 1:
                raise DevtoolError(f"{label}.source.ref expected one enabled Git source {ref!r}, found {len(matches)}")
            if ref not in strings(task.get("source_dependencies", []), f"{label}.source_dependencies"):
                raise DevtoolError(f"{label}.source.ref {ref!r} must appear in source_dependencies")
            if set(source) - {"ref", "path"}:
                raise DevtoolError(f"{label}.source.ref cannot declare another source")
            if "path" in source and source["path"] != matches[0]:
                raise DevtoolError(f"{label}.source.path expected {matches[0]!r} from {ref!r}, got {source['path']!r}")
            source = {"path": matches[0]}
            task["source"] = source
        if "source_test_commands" in task:
            if source.get("type", "git") != "git":
                raise DevtoolError(f"{label}.source_test_commands requires a checkout or local path")
            default = "source/" + name if "url" in source else None
            source_path = text(source.get("path", default), f"{label}.source.path")
            _source_tests(task, source_path, label)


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
    _expand_command_parts(document, path, layers[0].get("command_parts", {}))
    _resolve_source_bindings(document, path)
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
