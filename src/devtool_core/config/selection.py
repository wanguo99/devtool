"""Select a default project configuration without modifying its contents."""
from __future__ import annotations

import os
import json
import tempfile
from pathlib import Path

from ..model import DevtoolError
from .identity import default_config_path, find_config, project_root
from .loader import read_project
from ..runtime.output import prepare_output, output_root


def select_default(project, filename, *, allow_providers=False):
    """Validate a configuration, then atomically publish the default link."""
    selection = find_config(project, config=filename)
    read_project(selection.path, root=selection.root, allow_providers=allow_providers)
    default = output_root(selection.root) / '.devtool.toml'
    # A regular old configuration remains untouched; the new selection is a
    # different file, and may explicitly select that regular TOML.
    if default.is_file() and default.resolve() == selection.path and default.is_symlink():
        return selection
    if default.exists() and not default.is_symlink():
        raise DevtoolError(f"{default} is a regular file; refusing to overwrite")
    prepare_output(selection.root)
    with tempfile.TemporaryDirectory(prefix=".devtool-config-", dir=default.parent) as temporary:
        link = Path(temporary) / default.name
        link.symlink_to(os.path.relpath(selection.path, default.parent))
        if default.exists() and not default.is_symlink():
            raise DevtoolError(f"{default.name} became a regular file; refusing to overwrite it")
        os.replace(link, default)
    return selection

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
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (Path(parent)/d).is_symlink())
            if selected and Path(parent) == directory:
                dirs[:] = [d for d in dirs if d in selected]
                continue
            candidates.extend(Path(parent)/f for f in files if f.endswith(".toml"))
    default = default_config_path(root)
    current = default.resolve() if default.suffix == ".toml" and default.is_file() else None
    if current is not None and not selected:
        candidates.append(current)
    result = set()
    for path in candidates:
        if not path.is_relative_to(root) or (path != current and any(part.startswith(".") for part in path.relative_to(root).parts)):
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


def select_interactive(project, *, allow_providers=False):
    root = project_root(project)
    choices = configuration_choices(root)
    if not choices:
        raise DevtoolError("no valid configurations found in the project root or configs/; use config FILE")
    default = default_config_path(root)
    current = default.resolve() if default.suffix == ".toml" and default.is_file() else None
    print("Select project configuration (0 = cancel):", flush=True)
    for number, path in enumerate(choices, 1):
        marker = " * (current)" if path == current else ""
        print(f"  {number:2}. {path.relative_to(root).as_posix()}{marker}")
    while True:
        try:
            value = input("Configuration number: ").strip()
        except EOFError:
            return None
        if value in ("", "0", "q", "Q"):
            return None
        if value.isascii() and value.isdecimal() and len(value) <= 10:
            index = int(value)
            if 1 <= index <= len(choices):
                return select_default(root, choices[index-1], allow_providers=allow_providers)
        print(f"Invalid selection; enter 1-{len(choices)} or 0 to cancel.")
