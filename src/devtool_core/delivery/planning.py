"""Translate validated staging declarations into helper argument vectors."""
from __future__ import annotations

from pathlib import Path
import json

from ..runtime.targets import remote_child
from ..model import DevtoolError
from ..runtime import helper_command
from ..runtime.docker import image_ref


def local_child(root: Path, value: str):
    path = Path(value)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise DevtoolError(f"transfer source must be project-relative: {value!r}")
    full = root / path
    if not full.resolve().is_relative_to(root.resolve()) or full.resolve() == root.resolve():
        raise DevtoolError(f"transfer source escapes project: {value!r}")
    return full


def target_flags(target):
    args = ["--host", target.host, "--port", str(target.port), "--workdir", target.workdir]
    if target.identity:
        args += ["--identity", target.identity]
    if target.engine:
        args += ["--engine", target.engine]
    return args


def transfer_command(transfer, target, render, root, config=None):
    kind = transfer["kind"]
    command = [*helper_command("transport"), kind]
    if kind == "remote-prepare":
        from .bootstrap import file_path, validate_dependencies
        if config is None:
            raise DevtoolError("remote preparation requires a selected project configuration")
        command = [*helper_command("transport"), "prepare-remote", "--host", target.host,
                   "--port", str(target.port), "--workdir", target.workdir, "--root", str(root), "--config", str(config)]
        if target.identity:
            command += ["--identity", target.identity]
        if target.shared_root:
            command += ["--shared-root", target.shared_root, "--userdir", target.userdir]
        if "distribution" in transfer:
            command += ["--distribution", str((root / Path(render(transfer["distribution"])).expanduser()).resolve())]
        for name in transfer["files"]:
            value = file_path(render(name))
            local_child(root, value)
            command += ["--file", value]
        tools = [render(tool) for tool in transfer["tools"]]
        images = [{key: render(value) for key, value in item.items()} for item in transfer["images"]]
        validate_dependencies(tools, images)
        for tool in tools:
            command += ["--tool", tool]
        for item in images:
            command += ["--image-dependency", json.dumps(item, separators=(",", ":"))]
        return tuple(command)
    if target is not None:
        command += target_flags(target)
    if kind == "rsync":
        source = local_child(root, render(transfer["source"]))
        destination = render(transfer["destination"])
        remote_child(target.workdir, destination)
        command += ["--source", str(source), "--destination", destination]
    elif kind == "registry":
        image = image_ref(render(transfer["image"]))
        remote = image_ref(render(transfer.get("remote_image", transfer["image"])))
        command += ["--image", image, "--remote-image", remote]
    elif kind == "oci-delta":
        image = image_ref(render(transfer["image"]))
        destination = render(transfer["destination"])
        remote_child(target.workdir, destination)
        command += ["--image", image, "--destination", destination]
    elif kind in ("archive-pack", "archive-unpack"):
        command += ["--source", str(local_child(root,render(transfer["source"]))),
                    "--destination", str(local_child(root,render(transfer["destination"])))]
    else:
        raise DevtoolError(f"unsupported transfer: {kind}")
    return tuple(command)
