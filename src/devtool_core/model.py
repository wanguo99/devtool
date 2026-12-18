"""Shared task data and input validation."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import re


class DevtoolError(ValueError):
    """Invalid project configuration, input or execution plan."""


ID = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*\Z")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
SENSITIVE = re.compile(r"password|passwd|secret|token|credential|private.?key|authorization|api.?key", re.I)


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
    build: str | None
    clean: str | None
    distclean: str | None
    artifacts: tuple[tuple[Path, Path], ...]
    post_build: str | None = None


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
