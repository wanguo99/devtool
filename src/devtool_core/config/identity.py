"""Find a configuration and read project identity without loading providers."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ..model import DevtoolError, Project, identifier
from .schema import fields
from .transfer_history import parse_transfer_history
from .prefixes import parse_prefixes
from .document import read_document

CONFIG = "devtool.json"
LOCAL_CONFIG = ".devtool.json"


def default_config_path(root: Path, *, new=LOCAL_CONFIG) -> Path:
    """Prefer the local hidden selection; continue accepting legacy projects."""
    for name in (LOCAL_CONFIG, CONFIG):
        path = root / name
        if path.exists() or path.is_symlink():
            return path
    return root / new


class ConfigNotFound(DevtoolError):
    pass


@dataclass(frozen=True)
class ConfigSelection:
    root: Path
    path: Path


def project_root(project: str | Path | None = None, cwd: Path | None = None) -> Path:
    if project is not None:
        root = Path(project).expanduser().resolve()
        if not root.is_dir():
            raise DevtoolError("--project must be an existing directory; use -c to select a JSON file")
        return root
    start = (cwd or Path.cwd()).resolve()
    for directory in (start, *start.parents):
        candidate = default_config_path(directory)
        # An explicit default link anchors the workspace even if its target is
        # missing. Never unexpectedly discover a different parent configuration.
        if candidate.exists() or candidate.is_symlink():
            return directory
    return start


def config_path(root: Path, config: str | Path | None = None) -> Path:
    path = default_config_path(root) if config is None else root / Path(config).expanduser()
    if path.suffix.lower() != ".json":
        raise DevtoolError("configuration must be a JSON file")
    return path


def find_config(project: str | Path | None = None, cwd: Path | None = None,
                *, config: str | Path | None = None) -> ConfigSelection:
    root = project_root(project, cwd)
    candidate = config_path(root, config)
    if not candidate.is_file():
        if config is not None or candidate.is_symlink() or candidate.exists():
            raise DevtoolError(f"no configuration file at {candidate}")
        raise ConfigNotFound("no default configuration selected; run devtool config, devtool init or specify -c")
    return ConfigSelection(root, candidate.resolve())


def project_name(directory: Path) -> str:
    """Derive a stable, filesystem-safe label when no project name is declared."""
    value = re.sub(r"[^A-Za-z0-9_.-]+", "-", directory.name).strip("._-")
    if not value:
        return "project"
    return value if value[0].isalpha() else "project-" + value


def configuration_name(data: dict, root: Path) -> str:
    schema = data.get("schema", 1)
    if type(schema) is not int or schema != 1:
        raise DevtoolError("unsupported configuration schema; expected 1")
    info = fields(data.get("project", {}), {"name"}, "project")
    return identifier(info.get("name", project_name(root)), "project name")


def read_identity(config: Path, *, root: Path | None = None, include_transfer_history=False) -> Project:
    """Read only the project identity; history and direct commands need no providers."""
    root = (root or config.parent).resolve()
    config = config.resolve()
    data = read_document(config)
    project = Project(configuration_name(data, root), root, {}, {}, {}, config=config,
                      prefixes=parse_prefixes(data))
    if include_transfer_history:
        from dataclasses import replace
        project = replace(project, transfer_history=parse_transfer_history(data, root))
    return project
