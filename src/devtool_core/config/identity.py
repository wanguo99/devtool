"""Find a configuration and read project identity without loading providers."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
import os
from ..runtime.output import output_root

from ..model import DevtoolError, Project, identifier
from .schema import fields
from .transfer_history import parse_transfer_history
from .prefixes import parse_prefixes
from ..profile import CONFIG, LOCAL_CONFIG, read_document


def default_config_path(root: Path, *, new=LOCAL_CONFIG) -> Path:
    """Read new selection first; preserve old choices until explicit migration."""
    selected = output_root(root) / LOCAL_CONFIG
    for path in (selected, root / LOCAL_CONFIG, root / '.devtool.json', root / CONFIG):
        if path.exists() or path.is_symlink():
            return path
    return root / new if new == CONFIG else selected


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
            raise DevtoolError("--project must be an existing directory; use -c to select a TOML file")
        return root
    start = (cwd or Path.cwd()).resolve()
    for directory in (start, *start.parents):
        candidate = directory / "output" / LOCAL_CONFIG
        if not (candidate.exists() or candidate.is_symlink()):
            candidate = next((directory / name for name in (LOCAL_CONFIG, ".devtool.json", CONFIG) if (directory / name).exists() or (directory / name).is_symlink()), candidate)
        # An explicit default link anchors the workspace even if its target is
        # missing. Never unexpectedly discover a different parent configuration.
        if candidate.exists() or candidate.is_symlink():
            return directory
    return start


def config_path(root: Path, config: str | Path | None = None) -> Path:
    path = default_config_path(root) if config is None else root / Path(config).expanduser()
    if path.suffix.lower() != ".toml":
        if config is None and path.name == ".devtool.json":
            original = os.readlink(path) if path.is_symlink() else str(path)
            raise DevtoolError(f"legacy JSON selection {path} -> {original}; explicitly select an existing TOML with devtool config FILE")
        raise DevtoolError("configuration must be a TOML file")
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
    info = fields(data.get("project", {}), {"name", "verifier", "verifier_sha256"}, "project")
    if "verifier" in info or "verifier_sha256" in info:
        name = info.get("verifier")
        if (not isinstance(name, str) or not name or Path(name).is_absolute() or ".." in Path(name).parts
                or not isinstance(info.get("verifier_sha256"), str)
                or not re.fullmatch("[0-9a-f]{64}", info["verifier_sha256"])):
            raise DevtoolError("invalid project verifier or missing approval digest")
    return identifier(info.get("name", project_name(root)), "project name")


def read_identity(config: Path, *, root: Path | None = None, include_transfer_history=False) -> Project:
    """Read only the project identity; history and direct commands need no providers."""
    root = (root or config.parent).resolve()
    config = config.resolve()
    data = read_document(config, root=root)
    project = Project(configuration_name(data, root), root, {}, {}, {}, config=config,
                      prefixes=parse_prefixes(data))
    if include_transfer_history:
        from dataclasses import replace
        project = replace(project, transfer_history=parse_transfer_history(data, root))
    return project
