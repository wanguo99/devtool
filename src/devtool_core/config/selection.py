"""Select a default project configuration without modifying its contents."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from ..model import DevtoolError
from .identity import CONFIG, find_config
from .loader import read_project


def select_default(project, filename, *, allow_providers=False):
    """Validate a configuration, then atomically publish the default link."""
    selection = find_config(project, config=filename)
    read_project(selection.path, root=selection.root, allow_providers=allow_providers)
    default = selection.root / CONFIG
    # Selecting the currently active file is harmless, including a regular
    # devtool.json in a project with only one configuration.
    if default.is_file() and default.resolve() == selection.path:
        return selection
    if default.exists() and not default.is_symlink():
        raise DevtoolError(
            "devtool.json is a regular file; move it to a named configuration before switching the default")
    with tempfile.TemporaryDirectory(prefix=".devtool-config-", dir=selection.root) as temporary:
        link = Path(temporary) / CONFIG
        link.symlink_to(os.path.relpath(selection.path, selection.root))
        if default.exists() and not default.is_symlink():
            raise DevtoolError("devtool.json became a regular file; refusing to overwrite it")
        os.replace(link, default)
    return selection
