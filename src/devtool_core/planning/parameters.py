"""Resolve typed defaults, render templates and track consumed parameters."""
from __future__ import annotations

from datetime import datetime, timezone
import os
import platform
import re
import shlex
from pathlib import Path

from .. import __version__
from ..model import DevtoolError, PLACEHOLDER, Project, ExcludedValues


def derived_default(kind, project):
    if kind == "engine_version":
        return __version__
    if kind == "half_cpus":
        try: count=len(os.sched_getaffinity(0))
        except (AttributeError,OSError): count=os.cpu_count() or 1
        return max(1,count//2)
    if kind == "host_arch":
        machine=platform.machine().lower()
        return {"x86_64":"amd64","aarch64":"arm64"}.get(machine,machine)
    if kind == "utc_tag":
        return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ").lower()
    if kind == "project_root": return str(project.root)
    if kind == "home": return str(Path.home())
    if kind == "uid": return os.getuid()
    if kind == "gid": return os.getgid()
    raise DevtoolError(f"unsupported derived default {kind}")


TOKENS = re.compile(r"\{\{\{\{|\}\}\}\}|" + PLACEHOLDER.pattern + r"|\{\{|\}\}")


class ParameterResolver:
    """Per-plan parameter state; no mutation of shared project configuration."""

    def __init__(self, project: Project, overrides: dict[str, str] | None = None):
        self.project = project
        self.overrides = overrides or {}
        unknown = set(self.overrides) - set(project.parameters)
        if unknown:
            raise DevtoolError("unknown parameters: " + ", ".join(sorted(unknown)))
        for name in self.overrides:
            param = project.parameters[name]
            if param.derive == "engine_version":
                raise DevtoolError(f"cannot override engine version parameter {name}")
            if param.fixed:
                raise DevtoolError(f"cannot override fixed parameter {name}")
        self.values = {
            name: spec.parse(self.overrides[name], name) if name in self.overrides else spec.default
            for name, spec in project.parameters.items()
        }
        self.used = {}
        self.resolving = set()

    def value(self, key):
        if key not in self.values:
            raise DevtoolError(f"unknown parameter {key!r}")
        spec = self.project.parameters[key]
        if self.values[key] is None and spec.derive:
            if key in self.resolving:
                raise DevtoolError(f"cyclic derived parameter {key!r}")
            self.resolving.add(key)
            try:
                derive = spec.derive
                if isinstance(derive, dict):
                    method = derive["kind"]
                    if method == "file_exists":
                        path = Path(derive["path"])
                        value = derive["exists"] if (self.project.root / path).exists() else derive["missing"]
                    elif method == "first":
                        value = None
                        for ref in derive["parameters"]:
                            candidate = self.value(ref)
                            if candidate not in derive.get("skip", [""]):
                                value = candidate
                                break
                    elif method == "map":
                        original = self.value(derive["parameter"])
                        value = derive["values"].get(str(original).lower() if isinstance(original, bool) else str(original), original)
                    elif method == "format":
                        value = self.render(derive["template"])
                    else:
                        value = shlex.quote(str(self.value(derive["parameter"])))
                else:
                    value = derived_default(derive, self.project)
                self.values[key] = spec.parse(value, key)
            finally:
                self.resolving.remove(key)
        if self.values[key] is None:
            raise DevtoolError(f"missing parameter {key!r}; specify --set {key}=VALUE")
        self.used[key] = self.values[key]
        return self.values[key]

    def render(self, text):
        # Escaped braces and substituted values are literal output.
        def substitute(match):
            token = match.group(0)
            if token in ("{{{{", "}}}}"):
                return token[:2]
            if match.group(1) is None:
                raise DevtoolError(f"invalid unresolved parameter in {text!r}")
            item = self.value(match.group(1))
            return str(item).lower() if isinstance(item, bool) else str(item)

        return TOKENS.sub(substitute, text)

    def condition(self, when):
        return all(self.value(key) not in choices.values if isinstance(choices, ExcludedValues)
                   else self.value(key) in choices for key, choices in when.items())

    def check_unused(self):
        unused = set(self.overrides) - set(self.used)
        if unused:
            raise DevtoolError("unused parameters for this task: " + ", ".join(sorted(unused)))
