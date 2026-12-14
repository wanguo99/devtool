"""Interactive selection and offline validation of project and device inputs."""
import json
import os
from pathlib import Path
import sys

from ..model import DevtoolError
from ..planning.device import bind
from .defaults import BOTH, DEVICE, PROFILE, save, snapshot, target
from .device import read_device
from .identity import CONFIG, find_config, project_root
from .loader import read_project


def configuration_choices(root):
    """Only inspect project-level TOML and the conventional configs tree.

    Never traverse source checkouts, caches, hidden directories or symlink
    directories, and never execute providers while discovering choices.
    """
    scopes = os.environ.get("DEVTOOL_CONFIG_DIRS")
    selected = set(scopes.split(os.pathsep)) if scopes else set()
    if any(not key.isidentifier() for key in selected):
        raise DevtoolError("expected simple directory names in DEVTOOL_CONFIG_DIRS")
    candidates = [] if selected else list(root.glob("*.toml"))
    directory = root / "configs"
    if directory.is_dir() and not directory.is_symlink():
        for parent, dirs, files in os.walk(directory):
            dirs[:] = sorted(d for d in dirs if not (Path(parent) == directory and d == "device") and not d.startswith(".") and not (Path(parent)/d).is_symlink())
            if selected and Path(parent) == directory:
                dirs[:] = [d for d in dirs if d in selected]
                continue
            candidates.extend(Path(parent)/f for f in files if f.endswith(".toml"))
    result = set()
    for path in candidates:
        if not path.is_relative_to(root) or any(part.startswith(".") for part in path.relative_to(root).parts):
            continue
        if path.is_symlink():
            continue
        try:
            resolved = path.resolve()
            if not resolved.is_relative_to(root) or not resolved.is_file():
                continue
            read_project(resolved, root=root, allow_providers=False)
        except (DevtoolError, OSError, UnicodeError, json.JSONDecodeError):
            continue
        result.add(resolved)
    return sorted(result, key=lambda item: item.relative_to(root).as_posix())


def _device_choices(root, declaration):
    directory = root / "configs/device"
    if directory.resolve() != directory:
        return []
    choices = []
    for path in sorted(directory.glob("*.toml")):
        if path.name.startswith(".") or path.is_symlink():
            continue
        try:
            data = read_device(path)
            if declaration:
                bind(declaration, *data)
        except (DevtoolError, OSError):
            continue
        choices.append(path)
    return choices


def _choose(root, name, choices, current):
    if not choices:
        raise DevtoolError(f"no valid {name} choices; check configs/ or specify a file")
    print(f"Select {name} (0 = cancel):")
    default = None
    for number, path in enumerate(choices, 1):
        if path == current:
            default = number
        marker = " [current]" if path == current else ""
        print(f"  {number:2}. {path.relative_to(root)}{marker}")
    while True:
        value = input(f"Selection [{default}]: " if default else "Selection: ").strip()
        if value.lower() in ("0", "q"):
            raise EOFError
        if not value and default:
            return current
        if value.isascii() and value.isdecimal() and len(value) <= 10:
            index = int(value)
            if 1 <= index <= len(choices):
                return choices[index - 1]
        print(f"Invalid selection; enter 1-{len(choices)} or 0 to cancel.")


def _argument(items):
    if items is None:
        return None
    if len(items) != 1 or not items[0]:
        raise DevtoolError("specify each selection once with a nonempty path or omit its value for a menu")
    return items[0]


def _project(root, path, allow_providers):
    if path is None:
        path = root / CONFIG
        if not path.exists() and not path.is_symlink():
            return None
    selected = find_config(root, config=path)
    return read_project(selected.path, root=root, allow_providers=allow_providers)


def _display(root, profile, device):
    for label, path in (("Profile", profile), ("Device", device)):
        print(f"{label}: {os.path.relpath(path, root) if path else '(unset)'}")


def configure(args):
    root = project_root(args.project)
    profile, device = _argument(args.profile), _argument(args.device)
    if (args.clear or args.show) and (profile or device):
        raise DevtoolError("use --show or --clear alone")
    if args.clear:
        save(root, None, dict.fromkeys(BOTH))
        print("Selections cleared.")
        return 0
    if not args.show and not profile and not device:
        profile = device = True
    if (profile is True or device is True) and not sys.stdin.isatty():
        raise DevtoolError("selection requires a terminal; supply file paths or use config --show")
    before = snapshot(root)
    project_path = target(root, before[PROFILE])
    device_path = target(root, before[DEVICE])
    fallback = root / CONFIG
    if args.show:
        _display(root, project_path or (fallback if fallback.exists() else None), device_path)
    try:
        if profile is True:
            profile = _choose(root, "profile", configuration_choices(root), project_path or fallback)
        if profile:
            project_path = find_config(root, config=profile).path
        if device is True:
            project = _project(root, project_path, args.allow_providers)
            if project and not project.device:
                raise DevtoolError("project has no device declaration; use config --profile for build only")
            declaration = project.device if project else None
            name = f"device for {declaration['profile']}" if declaration else "device"
            device = _choose(root, name, _device_choices(root, declaration), device_path)
        if device:
            device_path = root / device
    except EOFError:
        print("Configuration unchanged.")
        return 0

    project = _project(root, project_path, args.allow_providers)
    if device_path:
        if not device_path.is_file():
            raise DevtoolError(f"missing device at {device_path}; run devtool config --device")
        data = read_device(device_path)
        if project:
            try:
                if not project.device:
                    raise DevtoolError("project has no device declaration")
                bind(project.device, *data)
            except DevtoolError as exc:
                raise DevtoolError(f"{exc}; reselect both with devtool config or reset with config --clear") from None
    if not args.show:
        save(root, before, {PROFILE: project_path, DEVICE: device_path})
        _display(root, project.config if project else None, device_path)
    return 0
