"""Export and replay verified Git identities using local donors only."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from ..artifacts import firmware
from ..artifacts.identity import digest_file
from ..artifacts.release_files import key, read, require
from ..artifacts.snapshot import git, observe
from ..runtime import external_environment


def export(job, image, approval):
    doc = firmware.verify(image, expected_root=approval, purpose="install")
    require(doc["build"]["profile_sha256"] == job["profile_sha256"], "different project profile")
    sources = {}
    components = {}
    for name, ref in doc["components"].items():
        row = read(image / ref["path"], ref["sha256"])
        components[name] = {field: row[field] for field in (
            "target_sha256", "compiler_image", "base_image", "argv", "artifact_profile", "runtime_layer_sha256")}
        for task, identity in row["sources"].items():
            require(sources.setdefault(task, identity) == identity, "inconsistent shared source")
    require(sources.keys() == job["sources"].keys(), "incomplete input lock")
    return dict(schema=1, release_id=doc["release_id"], manifest_sha256=approval, build=doc["build"],
                components=components, sources=sources, requires_snapshot=sorted(
                    name for name, source in sources.items() if source["dirty"]))


def clone(donor, path, head, branch, origin):
    require(donor.resolve() == donor and (donor / ".git").exists(), "missing local donor")
    require(git(donor, "config", "--get", "remote.origin.url") == origin, "different donor origin")
    require(re.fullmatch("[0-9a-f]{40,64}", head), "expected Git commit")
    env = dict(external_environment(), GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0")
    subprocess.run(["git", "clone", "--local", "--no-hardlinks", "--no-checkout", "--no-recurse-submodules",
                    "--", str(donor), str(path)], check=True, env=env)
    if branch:
        git(path, "check-ref-format", "--branch", branch)
        git(path, "checkout", "-B", branch, head)
    else:
        git(path, "checkout", "--detach", head)
    git(path, "remote", "set-url", "origin", origin)


def restore(root, donor, specs, inputs):
    require(not any(r["dirty"] for r in inputs.values()), "uncommitted edits require original snapshots")
    require(not (root / "source").exists() and not (root / "source").is_symlink(), "source already exists")
    with tempfile.TemporaryDirectory(dir=root, prefix=".sources-") as tmp:
        for name, row in inputs.items():
            spec = specs[name]
            rel = Path(spec["path"])
            require(rel.parts[:1] == ("source",) and ".." not in rel.parts and len(rel.parts) > 1,
                    "restore requires project-relative source checkouts")
            path = Path(tmp) / rel
            source = donor / rel
            clone(source, path, row["head"], row["actual_branch"], spec["url"])
            for child, link in row["gitlinks"].items():
                if not link["actual"]:
                    continue
                child = Path(child)
                require(not child.is_absolute() and ".." not in child.parts and (path / child).resolve() == path / child,
                        "unsafe submodule path")
                clone(source / child, path / child, link["actual"], "",
                      git(source / child, "config", "--get", "remote.origin.url"))
            require(observe(Path(tmp), name, spec) == row, "restored source differs: " + name)
        os.rename(Path(tmp) / "source", root / "source")


def command(job, argv):
    parser = argparse.ArgumentParser(prog="source-lock", allow_abbrev=False)
    sub = parser.add_subparsers(dest="action", required=True)
    save = sub.add_parser("export")
    save.add_argument("--image", type=Path, required=True)
    save.add_argument("--expected-root", required=True)
    save.add_argument("--output", type=Path, required=True)
    for action in ("verify", "restore"):
        p = sub.add_parser(action)
        p.add_argument("--lock", type=Path, required=True)
        p.add_argument("--expected-lock", required=True)
        if action == "verify":
            p.add_argument("--image", type=Path)
        else:
            p.add_argument("--from-project", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == "export":
        doc = export(job, args.image.absolute(), args.expected_root)
        with args.output.open("x") as file:
            json.dump(doc, file, sort_keys=True, indent=2)
        return dict(lock_sha256=digest_file(args.output), requires_snapshot=doc["requires_snapshot"])
    doc = read(args.lock.absolute(), args.expected_lock)
    require(doc["schema"] == 1 and doc["build"]["profile_sha256"] == job["profile_sha256"]
            and doc["sources"].keys() == job["sources"].keys(), "lock profile mismatch")
    root = Path(job["root"])
    if args.action == "restore":
        restore(root, args.from_project.absolute(), job["sources"], doc["sources"])
    elif args.image:
        require(export(job, args.image.absolute(), doc["manifest_sha256"]) == doc, "lock differs from image")
    for task, spec in job["sources"].items():
        require(observe(root, task, spec) == doc["sources"][task], "different source: " + task)
    return dict(verified=True, release_id=key(doc["release_id"]))
