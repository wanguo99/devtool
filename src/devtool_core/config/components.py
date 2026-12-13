"""Compile declared component members into ordinary tasks without parsing commands."""
from pathlib import Path
import re

from ..model import DevtoolError, identifier, strings, text
from ..profile import source_order
from .modules import task_leaves
from .schema import fields, mapping


def require(condition, message):
    if not condition:
        raise DevtoolError(message)


def compile_members(data, config, root, deployment):
    firmware = data.get("firmware", {})
    if "members" not in firmware:
        return None
    members = mapping(firmware["members"], "firmware.members")
    require(members.keys() == set(firmware["services"].values()), "firmware members must cover image keys")
    for key in ("platform", "architecture"):
        identifier(firmware.get(key), "firmware." + key)
    require(config.is_relative_to(root), "component project must be within project root")
    key = config.relative_to(root).with_suffix("")
    if key.parts[0] == "configs":
        key = key.relative_to("configs")
    leaves = task_leaves(data["tasks"])
    rows = {}
    for name, (spec, groups, _) in leaves.items():
        if spec.get("status") == "disabled":
            continue
        row = data["tasks"]
        for part in (*groups, name):
            row = row[part]
        rows[".".join((*groups, name))] = row
    lookup = {name.split(".")[-1]: name for name in rows}
    sources = {}
    for name, row in rows.items():
        src = row.get("source", {})
        if "url" in src:
            sources[name] = dict(src)
            if src.get("type", "git") == "git":
                sources[name].setdefault("path", "source/" + name.split(".")[-1])

    def deps(task):
        for ref in rows[task].get("source_dependencies", []):
            require(ref in lookup and lookup[ref] in sources, "unknown component input " + ref)
            yield lookup[ref]

    def image_ref(task):
        src = sources.get(task, {})
        ref = src.get("url", "")
        require(src.get("type") == "docker" and src.get("platform") == "linux/" + firmware["architecture"]
                and re.fullmatch(r"[^@\s]+@sha256:[a-f0-9]{64}", ref), "expected pinned image for " + task)
        return ref

    components, auxiliary, operations = {}, {}, {}
    for slot, member in members.items():
        identifier(slot, "member key")
        fields(member, {"task", "source"}, "firmware member")
        if set(member) == {"source"}:
            auxiliary[slot] = image_ref(text(member["source"], "member source"))
            continue
        task = text(member.get("task"), "member task")
        require(set(member) == {"task"} and task in rows, "expected a single known task for " + slot)
        row = rows[task]
        operation = "build." + task.split(".")[-1]
        require(operation not in operations, "duplicate component task")
        operations[operation] = slot
        build = fields(row.get("build"), {"commands", "builder_image", "build_dir", "output_dir",
                                          "description", "forward_args", "test_only"}, task + ".build")
        image = fields(row.pop("image", None), {"commands", "base_image", "runtime_dir", "runtime_sha256", "dependencies"},
                       task + ".image")
        primary = row.get("source", {}).get("path", sources.get(task, {}).get("path"))
        inputs = [n for n in source_order(task, deps) if n in sources]
        primary = [n for n in inputs if sources[n].get("path") == primary]
        require(len(primary) == 1, "expected one primary source for " + task)
        base = [lookup[n] for n in row.get("download_dependencies", []) if n in lookup
                and sources.get(lookup[n], {}).get("type") == "docker"
                and sources[lookup[n]].get("url") == image.get("base_image")]
        require(len(base) == 1, "expected a declared primary base image for " + task)
        comp = dict(task=task, inputs=inputs, primary=primary[0], base_image=image_ref(base[0]))
        for name in ("build_dir", "output_dir", "builder_image"):
            comp[name] = text(build.pop(name, None), name).replace("{{config_key}}", key.as_posix())
        comp["test_only"] = build.pop("test_only", False)
        require(type(comp["test_only"]) is bool, "test_only must be boolean")
        require("{{build_id}}" not in comp["build_dir"] and "{{build_id}}" in comp["output_dir"],
                "build_id belongs only in the component output directory")
        comp["runtime_dir"] = text(image.get("runtime_dir"), "runtime_dir")
        runtime = Path(comp["runtime_dir"])
        require(not runtime.is_absolute() and ".." not in runtime.parts and runtime.parts,
                "runtime_dir must be project-relative")
        comp["runtime_layer_sha256"] = text(image.get("runtime_sha256"), "runtime_sha256")
        require(re.fullmatch("[a-f0-9]{64}", comp["runtime_layer_sha256"]), "invalid runtime layer digest")
        comp["dependencies"] = list(strings(image.get("dependencies", []), "image dependencies"))
        commands = build.get("commands")
        require(isinstance(commands, list) and len(commands) == 1, "one build command required")
        args = strings(commands[0], "component arguments")
        require(args and not build.get("forward_args", False), "fixed component command required")
        build["forward_args"] = False
        build["commands"] = [[arg.replace("{{build_dir}}", "/work/build")
                               .replace("{{output_dir}}", "/work/export/result")
                               .replace("{{deps_dir}}", "/inputs/deps") for arg in args]]
        cmds = image.get("commands")
        require(isinstance(cmds, list) and len(cmds) == 1, "one image command required")
        comp["image"] = list(strings(cmds[0], "image arguments"))
        require(comp["image"], "empty image command")
        components[slot] = comp
    require(components, "at least one built member is required")
    requires = list(dict.fromkeys(dep for c in components.values() for dep in c["dependencies"]))
    generated = {
        "image": {"build": {"dependencies": [*operations, *requires], "commands": [["seal"]]}},
        "all": {"build": {"dependencies": ["build.image"]}},
        "reimage": {"dependencies": requires, "commands": [["reimage"]], "forward_args": True},
    }
    for name in ("describe-members", "candidate", "verify-firmware", "protect-firmware", "clean-local",
                 "source-lock", "inspect-runtime-layer", "release-local-reference"):
        generated[name] = {"commands": [[name]], "forward_args": True}
    require(not generated.keys() & leaves.keys(), "reserved component task name")
    data["tasks"].update(generated)
    actions = {name: name for name in generated if name not in ("image", "all")}
    return dict(firmware=firmware, deployment=deployment, components=components, auxiliary=auxiliary,
                operations=operations, actions={**actions, "build.image": "seal"},
                sources={n: sources[n] for c in components.values() for n in c["inputs"]})
