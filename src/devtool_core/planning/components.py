"""Resolve per-invocation paths without creating outputs or looking up cached builds."""
from copy import deepcopy
from pathlib import Path
import hashlib
import re

from ..model import DevtoolError


def profile_digest(project):
    return hashlib.sha256(project.effective_config).hexdigest()


def resolve(project, params, steps):
    meta = deepcopy(project.components)
    selected = [s.task for s in steps if s.task in meta["operations"] or s.task in meta["actions"]]
    if not selected:
        return None
    meta.update(root=str(project.root), config=str(project.config), profile_sha256=profile_digest(project),
                selected=selected)
    if not set(selected) & {*meta["operations"], "build.image", "reimage"}:
        return meta
    build_id = str(params.value("build_id"))
    if not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", build_id):
        raise DevtoolError("invalid build_id")
    meta.update(build_id=build_id, profile=str(params.value("build_profile")) if "build_profile" in project.parameters else "")
    seen = []
    for slot, component in meta["components"].items():
        for key, namespace in (("build_dir", "build"), ("output_dir", "target")):
            path = Path(params.render(component[key]))
            if (len(path.parts) < 2 or path.parts[0] != namespace or ".." in path.parts
                    or path.parts[1] in ("cache", "logs") or (namespace == "target" and
                    (len(path.parts) < 3 or path.parts[1] != build_id))):
                raise DevtoolError(f"invalid component {key} for {slot}")
            if any(path.is_relative_to(p) or p.is_relative_to(path) for p in seen):
                raise DevtoolError(f"component directories overlap at {slot}")
            seen.append(path)
            component[key] = str(path)
        builder = params.render(component["builder_image"])
        if not re.fullmatch(r"(?:[^@\s]+@)?sha256:[0-9a-f]{64}", builder):
            raise DevtoolError("builder_image must be immutable")
        component["builder_image"] = builder
        def argument(arg):
            for var in ("target_dir", "image_ref", "runtime_dir", "base_image"):
                arg = arg.replace("{{" + var + "}}", "{{{{" + var + "}}}}")
            return params.render(arg)
        component["image"] = [argument(arg) for arg in component["image"]]
    return meta
