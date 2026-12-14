"""Immutable command descriptions and serializable execution plans."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import re
import hashlib
import json


class DevtoolError(ValueError):
    """Invalid project configuration, input or execution plan."""


DEFAULT_REMOTE_PREFIX = "/usr/local"


def naming_environment_key(name: str):
    return (name in {"DEVTOOL_LOCAL_USER", "DEVTOOL_LOCAL_USER_KEY", "DEVTOOL_WORKSPACE_ID",
                     "DEVTOOL_REMOTE_HOST", "DEVTOOL_REMOTE_WORKDIR", "DEVTOOL_REMOTE_PORT", "DEVTOOL_REMOTE_ENGINE"} or
            name.startswith(("DEVTOOL_PREFIX_", "DEVTOOL_USER_PREFIX_")))


ID = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*\Z")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
SENSITIVE = re.compile(r"password|passwd|secret|token|credential|private.?key|authorization|api.?key", re.I)
PLACEHOLDER = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")


def identifier(value: str, label: str) -> str:
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise DevtoolError(f"invalid {label}: {value!r}")
    return value


def text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or "\0" in value:
        raise DevtoolError(f"{label} must be a non-empty string")
    return value


def strings(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise DevtoolError(f"{label} must be an array of strings")
    return tuple(text(item, label) for item in value)


@dataclass(frozen=True)
class Parameter:
    kind: str = "string"
    default: str | int | bool | None = None
    choices: tuple[str | int | bool, ...] = ()
    description: str = ""
    derive: str | dict = ""
    fixed: bool = False

    def parse(self, value: Any, name: str):
        if self.kind == "string":
            result = value if isinstance(value, str) and "\0" not in value else None
        elif self.kind == "integer":
            result = value if type(value) is int else None
            if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value):
                result = int(value)
        elif self.kind == "boolean":
            result = value if type(value) is bool else None
            if value in ("true", "false"):
                result = value == "true"
        else:
            raise DevtoolError(f"unsupported parameter type {self.kind!r}")
        if result is None or self.choices and result not in self.choices:
            raise DevtoolError(f"invalid value for parameter {name!r} (type={self.kind}, choices={self.choices})")
        return result


@dataclass(frozen=True)
class CommandStep:
    argv: tuple[str, ...]
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    secret_env: dict[str, str] = field(default_factory=dict)
    timeout: int | None = None
    target: str | None = None
    when: dict[str, tuple[str | int | bool, ...]] = field(default_factory=dict)
    transfer_module: str = ""
    arguments: tuple[tuple[tuple[str, ...], dict], ...] = ()
    interrupt_policy: str | None = None
    termination_grace_seconds: int | None = None


@dataclass(frozen=True)
class ExcludedValues:
    """A condition that matches values outside its configured list."""
    values: tuple[str | int | bool, ...]


@dataclass(frozen=True)
class Option:
    parameter: str
    value: str | int | bool | None = None


@dataclass(frozen=True)
class Task:
    name: str
    description: str = ""
    dependencies: tuple[str, ...] = ()
    commands: tuple[tuple[str, ...], ...] = ()
    cwd: str = "."
    env: dict[str, str] = field(default_factory=dict)
    secret_env: dict[str, str] = field(default_factory=dict)
    resources: tuple[str, ...] = ("project",)
    timeout: int | None = None
    artifacts: tuple[str, ...] = ()
    target: str = "local"
    transfers: tuple[dict[str, Any], ...] = ()
    requires: tuple[str, ...] = ()
    verify_manifests: tuple[str, ...] = ()
    manifest: str = ""
    images: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    steps: tuple[CommandStep, ...] = ()
    when: dict[str, tuple[str | int | bool, ...]] = field(default_factory=dict)
    on_failure: tuple[tuple[str, ...], ...] = ()
    cleanup: tuple[tuple[str, ...], ...] = ()
    forward_args: bool = False
    interrupt_policy: str = "terminate"
    termination_grace_seconds: int = 3


@dataclass(frozen=True)
class Target:
    name: str
    kind: str
    workdir: str
    host: str = ""
    port: int = 22
    identity: str = ""
    container: str = ""
    engine: str = ""
    shared_root: str = ""
    userdir: str = ""
    known_hosts: str = ""


@dataclass(frozen=True)
class TransferHistory:
    enabled: bool = False
    path: Path = Path(".devtool/transfer-history.jsonl")
    max_records: int = 1000

    def public(self):
        return {"enabled": self.enabled, "path": str(self.path), "max_records": self.max_records}


@dataclass(frozen=True)
class Project:
    name: str
    root: Path
    tasks: dict[str, Task]
    parameters: dict[str, Parameter]
    aliases: dict[str, str]
    default_module: str = "all"
    targets: dict[str, Target] = field(default_factory=dict)
    options: dict[str, Option] = field(default_factory=dict)
    transfer_history: TransferHistory = field(default_factory=TransferHistory)
    disabled_tasks: tuple[str, ...] = ()
    config: Path | None = None
    prefixes: dict[str, str] = field(default_factory=dict)
    effective_config: bytes | None = None
    device: dict | None = None
    components: dict | None = None

    @property
    def remote_workspace_prefix(self):
        return self.prefixes.get("workdir", DEFAULT_REMOTE_PREFIX)

    def prefix_environment(self):
        return {"DEVTOOL_PREFIX_" + name.upper(): value for name, value in self.prefixes.items()}


@dataclass(frozen=True)
class Step:
    task: str
    index: int
    argv: tuple[str, ...]
    cwd: Path
    env: dict[str, str] = field(default_factory=dict)
    secret_env: dict[str, str] = field(default_factory=dict)
    timeout: int | None = None
    target: str = "local"
    target_kind: str = "local"
    tools: tuple[str, ...] = ()
    transfer_info: dict[str, Any] = field(default_factory=dict)
    interrupt_policy: str = "terminate"
    termination_grace_seconds: int = 3

    def public(self):
        value = {"task": self.task, "index": self.index, "argv": list(self.argv),
                "cwd": str(self.cwd), "env": self.env, "secret_env": self.secret_env,
                "timeout": self.timeout, "target": self.target, "target_kind": self.target_kind, "tools": list(self.tools)}
        if self.interrupt_policy != "terminate":
            value["interrupt_policy"] = self.interrupt_policy
        if self.termination_grace_seconds != 3:
            value["termination_grace_seconds"] = self.termination_grace_seconds
        if self.transfer_info:
            value["transfer_info"] = self.transfer_info
        return value


@dataclass(frozen=True)
class Plan:
    project: str
    root: Path
    requested: str
    tasks: tuple[str, ...]
    steps: tuple[Step, ...]
    parameters: dict[str, str | int | bool]
    resources: tuple[str, ...] = ()
    artifacts: dict[str, tuple[Path, ...]] = field(default_factory=dict)
    required_paths: dict[str, tuple[Path, ...]] = field(default_factory=dict)
    verify_manifests: dict[str, tuple[Path, ...]] = field(default_factory=dict)
    manifest_outputs: dict[str, Path] = field(default_factory=dict)
    images: dict[str, tuple[str, ...]] = field(default_factory=dict)
    required_tools: dict[str, tuple[str, ...]] = field(default_factory=dict)
    recovery_steps: dict[str, tuple[Step, ...]] = field(default_factory=dict)
    cleanup_steps: dict[str, tuple[Step, ...]] = field(default_factory=dict)
    transfer_history: TransferHistory = field(default_factory=TransferHistory)
    config: Path | None = None
    effective_config: bytes | None = None
    ssh_targets: tuple[tuple[str, int], ...] = ()

    components: dict | None = None

    def all_steps(self):
        return (*self.steps, *(step for steps in self.recovery_steps.values() for step in steps),
                *(step for steps in self.cleanup_steps.values() for step in steps))

    def public(self):
        value = {"schema": 1, "project": self.project, "root": str(self.root),
                "requested": self.requested, "tasks": list(self.tasks),
                "parameters": self.parameters, "steps": [step.public() for step in self.steps],
                "resources": list(self.resources),
                "artifacts": {task: [str(p) for p in paths] for task, paths in self.artifacts.items()},
                "required_paths": {task: [str(p) for p in paths] for task, paths in self.required_paths.items()},
                "verify_manifests": {task: [str(p) for p in paths] for task, paths in self.verify_manifests.items()},
                "manifest_outputs": {task: str(path) for task, path in self.manifest_outputs.items()},
                "images": {task: list(images) for task, images in self.images.items()},
                "required_tools": {task: list(tools) for task,tools in self.required_tools.items()},
                "on_failure": {task: [step.public() for step in steps] for task,steps in self.recovery_steps.items()},
                "cleanup": {task: [step.public() for step in steps] for task,steps in self.cleanup_steps.items()}}
        if self.components:
            value["component_plan"] = {k: self.components[k] for k in
                                       ("components", "auxiliary", "profile_sha256", "sources", "firmware", "deployment", "slots", "partial", "image_only")
                                       if k in self.components}
        if self.transfer_history.enabled:
            value["transfer_history"] = self.transfer_history.public()
        if self.config is not None:
            value["config"] = str(self.config)
        value["digest"] = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return value


@dataclass(frozen=True)
class Source:
    url: str
    type: str
    default: bool
    branch: str = ""
    submodules: bool = False
    platform: str = ""


@dataclass(frozen=True)
class BuildTask:
    name: str
    source_dir: Path
    source: Source | None
    dependencies: tuple[str, ...]
    build_dir: Path | None
    builder_image: str | None
    build_command: str | None
    clean_command: str | None
    artifacts: tuple[tuple[Path, Path], ...]


@dataclass(frozen=True)
class Configuration:
    root: Path
    path: Path
    data: dict
    tasks: dict[str, BuildTask] = field(default_factory=dict)

    @property
    def name(self):
        return self.path.stem

    @property
    def output(self):
        return self.root / "output" / self.name
