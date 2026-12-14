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
    if "jobs" in project.parameters:
        meta["jobs"] = str(params.value("jobs"))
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
        component["image"] = [params.render(arg) for arg in component["image"]]
    return meta


def build_plan(project, module, overrides, *, image_only=False, packaging=()):
    """Select buildable image keys while keeping seal as the only publication step."""
    from dataclasses import replace
    from .planner import make_plan

    members = project.components["components"]
    if module is not None and module not in members:
        raise DevtoolError("expected a buildable image key: " + ", ".join(sorted(members)))
    if packaging and not image_only:
        raise DevtoolError("explicit package inputs require build --image-only")
    if module and packaging:
        raise DevtoolError("choose a module or explicit package inputs, not both")
    slots = [module] if module else list(members)
    tasks = project.tasks.copy()
    deps = tuple(op for op, slot in project.components["operations"].items() if slot in slots)
    tasks["build.image"] = replace(tasks["build.image"], dependencies=() if image_only else deps)
    plan = make_plan(replace(project, tasks=tasks), "build.image", overrides)
    job = plan.components
    job.update(slots=slots, image_only=image_only, packaging=list(packaging),
               partial=bool(module and len(project.components["firmware"]["members"]) > 1))
    if not image_only and not set(deps) <= set(job["selected"]):
        raise DevtoolError("a required component build is disabled")
    return plan
