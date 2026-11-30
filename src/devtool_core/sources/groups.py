"""Expand declarative source groups into ordinary engine tasks."""
from __future__ import annotations

from pathlib import Path
import re

from ..model import DevtoolError, Task, identifier, strings, text
from ..runtime import helper_command
from .paths import SHA, source_layout


def source_tasks(raw, root: Path, *, actions=("clone", "update")):
    """Translate source declarations into ordinary engine tasks, not a second runner."""
    if not isinstance(raw, dict):
        raise DevtoolError("sources must be a table")
    generated = {}
    groups = {"all": []}
    paths = set()
    for name, item in raw.items():
        identifier(name, "source name")
        if not isinstance(item, dict):
            raise DevtoolError(f"invalid source {name}")
        url = text(item.get("url"), f"sources.{name}.url")
        kind = item.get("type", "git")
        common = {"type", "url", "groups", "default"}
        included = item.get("default", True)
        if type(included) is not bool:
            raise DevtoolError(f"source {name} default must be boolean")
        if kind == "git":
            if set(item) - (common | {"path", "branch", "revision", "submodules", "aliases"}):
                raise DevtoolError(f"invalid Git source {name}")
            path = text(item.get("path", "source/" + name), f"sources.{name}.path")
            aliases = strings(item.get("aliases", []), f"sources.{name}.aliases")
            if any("{{" in location for location in (path, *aliases)):
                raise DevtoolError("source checkout paths must be fixed to prevent overlapping destinations")
            locations, _ = source_layout(root, path, aliases, check_layout=bool(actions))
            for destination in locations:
                if any(destination == previous or destination.is_relative_to(previous) or previous.is_relative_to(destination) for previous in paths):
                    raise DevtoolError("source checkout paths overlap")
                paths.add(destination)
            if re.match(r"https?://[^/]+@",url,re.I):
                raise DevtoolError("do not embed credentials in source URLs")
            branch, revision = item.get("branch", ""), item.get("revision", "")
            if not isinstance(branch, str) or not isinstance(revision, str):
                raise DevtoolError(f"invalid branch/revision in source {name}")
            if branch and revision:
                raise DevtoolError(f"source {name} must choose branch or revision, not both")
            if revision and "{{" not in revision and not SHA.fullmatch(revision):
                raise DevtoolError(f"source {name} revision must be a full commit SHA")
            submodules = item.get("submodules", False)
            if type(submodules) is not bool:
                raise DevtoolError(f"source {name} submodules must be boolean")
            tools = ("git",)
        elif kind == "docker":
            if set(item) - (common | {"platform"}):
                raise DevtoolError(f"invalid Docker source {name}")
            from ..runtime.docker import pull_image_ref, PLATFORM
            pull_image_ref(url)
            platform = item.get("platform", "")
            if not isinstance(platform, str) or (platform and not PLATFORM.fullmatch(platform)):
                raise DevtoolError(f"invalid Docker source platform for {name}")
            tools = ("docker",)
        else:
            raise DevtoolError(f"unknown source type for {name}: {kind!r}")
        members = strings(item.get("groups", []), f"sources.{name}.groups")
        for group in (*members, name):
            identifier(group, "source group")
            if group == "all":
                raise DevtoolError("source group 'all' is reserved for the default selection")
            if name not in groups.setdefault(group, []):
                groups[group].append(name)
        if included:
            groups["all"].append(name)
        for action in actions:
            if kind == "git":
                command = [*helper_command("sources"), "clone" if action == "download" else action,
                           "--root", str(root), "--path", path, "--url", url]
                if branch:
                    command += ["--branch", branch]
                if revision:
                    command += ["--revision", revision]
                if submodules:
                    command.append("--submodules")
                for alias in aliases:
                    command += ["--alias", alias]
            else:
                command = ["docker", "pull"]
                if platform:
                    command += ["--platform", platform]
                command.append(url)
            key = f"source.{action}.{name}"
            generated[key] = Task(key, f"{action} source {name}", commands=(tuple(command),),tools=tools)
    for group, names in groups.items():
        if not names:
            continue
        for action in actions:
            key = f"{action}.{group}"
            generated[key] = Task(key, f"{action} source group {group}", dependencies=tuple(f"source.{action}.{name}" for name in names))
    return generated
