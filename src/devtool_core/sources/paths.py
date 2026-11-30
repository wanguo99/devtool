"""Source checkout path and revision rules."""
from __future__ import annotations

from pathlib import Path
import re

from ..model import DevtoolError

SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def source_path(root: Path, path: str, *, check_layout=True, allow_final_link=False):
    root = root.resolve()
    relative = Path(path)
    if relative.is_absolute() or not relative.parts or ".." in relative.parts or ".git" in relative.parts:
        raise DevtoolError("source path must be a dedicated project-relative directory")
    destination = root / relative
    # A delegated source backend may use its own layout/compatibility links.
    # Only native Git tasks resolve and enforce the actual destination layout.
    if not check_layout:
        return destination
    try:
        resolved = destination.resolve()
    except (OSError, RuntimeError) as exc:
        raise DevtoolError("invalid source checkout link") from exc
    if not resolved.is_relative_to(root) or resolved == root:
        raise DevtoolError("source path escapes project")
    folder = root
    for part in relative.parts:
        folder = folder / part
        if folder.is_symlink() and not (allow_final_link and folder == destination):
            raise DevtoolError(f"source path goes through a symlink: {folder}")
    return destination


def source_layout(root: Path, path: str, aliases=(), *, check_layout=True):
    """Resolve a checkout and explicitly declared alternative directory names.

    Existing physical checkouts are preserved in place. A link is accepted only
    when its ultimate destination is one of this source's declared locations.
    """
    locations = tuple(source_path(root, item, check_layout=check_layout,
                                  allow_final_link=bool(aliases))
                      for item in (path, *aliases))
    for index, location in enumerate(locations):
        if any(location == other or location.is_relative_to(other) or other.is_relative_to(location)
               for other in locations[:index]):
            raise DevtoolError("source path and aliases overlap")
    primary = locations[0]
    if not check_layout:
        return locations, primary
    for location in locations:
        if location.is_symlink() and location.resolve() not in locations:
            raise DevtoolError(f"source alias points outside its declared locations: {location}")
    physical = [location for location in locations if location.exists() and not location.is_symlink()]
    if len(physical) > 1:
        raise DevtoolError("multiple physical source checkouts; refusing to replace either")
    destination = physical[0] if physical else primary.resolve()
    for location in locations:
        if location.is_symlink() and location.resolve() != destination:
            raise DevtoolError(f"conflicting source alias: {location}")
    return locations, destination
