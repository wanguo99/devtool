"""Project discovery and validated JSON loading."""
from .identity import CONFIG, ConfigNotFound, find_config, project_root, config_path, project_name, read_identity
from .loader import read_project

__all__ = ["CONFIG", "ConfigNotFound", "find_config", "project_root", "config_path", "project_name", "read_identity", "read_project"]
