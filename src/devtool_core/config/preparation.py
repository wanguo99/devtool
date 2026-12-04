"""Decode explicitly declared remote deployment prerequisites."""
from ..model import DevtoolError, strings, text
from .schema import fields


def parse_preparation(value, label, targets, default_target):
    spec = fields(value, {"target", "distribution", "files", "dependencies"}, label)
    target = spec.get("target", default_target)
    if not isinstance(target, str) or target not in targets or targets[target].kind != "ssh":
        raise DevtoolError(f"{label} requires a named SSH target")
    files = strings(spec.get("files", []), label + ".files")
    if len(set(files)) != len(files):
        raise DevtoolError(f"duplicate preparation files in {label}")
    deps = fields(spec.get("dependencies", {}), {"tools", "images"}, label + ".dependencies")
    tools = strings(deps.get("tools", []), label + ".dependencies.tools")
    raw = deps.get("images", [])
    if not isinstance(raw, list):
        raise DevtoolError(f"{label}.dependencies.images must be an array")
    images = []
    for item in raw:
        item = fields(item, {"image", "platform"}, label + ".dependencies.images")
        images.append({"image": text(item.get("image"), label + ".image"),
                       "platform": text(item.get("platform"), label + ".platform")})
    result = {"kind": "remote-prepare", "target": target, "files": files, "tools": tools, "images": images}
    if "distribution" in spec:
        result["distribution"] = text(spec["distribution"], label + ".distribution")
    return result
