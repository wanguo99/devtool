"""Immutable delivery references and explicit retirement of completed local results."""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import nullcontext
import os
from pathlib import Path
import stat

from ..artifacts import firmware
from ..artifacts.identity import digest_file
from ..artifacts.release_files import read, sha
from ..artifacts.snapshot import digest, inventory
from ..runtime.output import layout_identity, secure_child
from .component_build import key, lock, require
from .state import atomic_json

RECORDS = {"image": ("firmware", "attempt.json", "SEALED"), "target": ("targets", "batch.json", "COMPLETE")}


def _state(output):
    marker = read(output / ".devtool-output.json")
    require(marker == layout_identity(Path(marker["project_root"])) and output.resolve() == output
            and output.stat().st_uid == os.getuid(), "unowned output root")
    state = output / "state"
    require(state.resolve() == state and state.is_dir(), "unowned release state")
    return state


def _guard(state):
    return lock(state / "locks" / "releases.lock")


def protect(output, build_id, reference, local_only=False, *, verification=None):
    """Pin approved bytes before opening any remote connection."""
    state = _state(output)
    with _guard(state):
        record = firmware.candidate(output, profile_sha256=None, build_id=key(build_id),
                                    verification=verification)
        row = dict(schema=1, release_id=build_id, manifest_sha256=record["manifest_sha256"],
                   kind="local-only" if local_only else "delivery")
        path = secure_child(state / "firmware-references") / (key(reference) + ".json")
        if path.exists() or path.is_symlink():
            require(read(path) == row, "immutable protection reference differs")
        else:
            atomic_json(path, row)
        return row


def _options(name, argv):
    parser = argparse.ArgumentParser(prog=name, allow_abbrev=False)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--plan-sha256")
    if name == "clean-local":
        parser.add_argument("--build-id")
        parser.add_argument("--kind", action="append", choices=tuple(RECORDS))
        parser.add_argument("--local-only", action="store_true")
        parser.add_argument("--resume")
    else:
        parser.add_argument("--reference", required=True)
    args = parser.parse_args(argv)
    require(args.apply == (args.plan_sha256 is not None), "apply requires a matching plan digest")
    return args


def _confirm(plan, args):
    plan["plan_sha256"] = digest(plan)
    if args.apply:
        require(not plan["blockers"] and args.plan_sha256 == plan["plan_sha256"],
                "retirement blocked or approved plan has changed")
    plan["applied"] = args.apply
    return plan


def release_local_reference(output, argv):
    args = _options("release-local-reference", argv)
    state = _state(output)
    with _guard(state) if args.apply else nullcontext():
        path = state / "firmware-references" / (key(args.reference) + ".json")
        row = read(path)
        require(row.get("kind") == "local-only", "cannot release a delivery reference")
        result = _confirm(dict(path=str(path), record=row, blockers=[]), args)
        if args.apply:
            path.unlink()
        return result


def _records(state, kind):
    bucket, filename, _ = RECORDS[kind]
    for path in sorted((state / bucket).glob("*/" + filename)):
        row = read(path)
        require(row["release_id"] == key(path.parent.name), "attempt ID mismatch")
        yield row


def _receipt(state, kind, version):
    bucket, filename, _ = RECORDS[kind]
    return state / bucket / key(version) / filename


def _check_references(state, version, kinds):
    blockers = []
    for path in (state / "firmware-references").glob("*.json"):
        row = read(path)
        if key(row["release_id"]) == version:
            blockers.append("protected by " + path.stem)
    for kind in RECORDS:
        current = defaultdict(list)
        for row in _records(state, kind):
            name = row["release_id"]
            if row["state"] in {"RETIRED", "FAILED"}:
                continue
            if row["state"] != RECORDS[kind][2]:
                blockers.append("active or uncertain " + kind + " attempt " + name)
                continue
            if kind == "target":
                for slot in row["targets"]:
                    current[(row["profile_sha256"], slot)].append((row["started_at_ns"], name))
                continue
            current[row["profile_sha256"]].append((row["started_at_ns"], name))
            if name == version and "image" in kinds:
                continue
            directory = state.parent / "image" / name
            manifest = read(directory / "manifest.json", row["manifest_sha256"])
            if "image" in kinds and str(state.parent / "image" / version) in row.get("input_packages", []):
                blockers.append("firmware is an input of " + name)
            if "target" in kinds and any(image["component"] and image["build_id"] == version
                                         for image in manifest["images"].values()):
                blockers.append("target used by firmware " + name)
        if kind in kinds and any(version in {name for _, name in sorted(group, reverse=True)[:2]}
                                 for group in current.values()):
            blockers.append("current or previous " + kind + " release")
    return sorted(set(blockers))


def _validate_target(folder, record):
    found = {}
    paths = set()
    for path in folder.rglob(".devtool-target.json"):
        row = read(path)
        slot = key(row["slot"])
        require(row["build_id"] == record["release_id"] and slot not in found and path.parent != folder,
                "unexpected target identity")
        found[slot] = digest(row)
        entries = inventory(path.parent)
        del entries[path.name]
        require(digest(entries) == row["target_sha256"], "target contents differ")
        paths.update(path.parent / name for name in entries)
        paths.add(path)
        paths.update(parent for parent in path.parents if parent.is_relative_to(folder))
    require(found and found == record["targets"] and paths == {folder, *folder.rglob("*")},
            "unowned or missing target files")


def _tree(folder):
    require(folder.is_dir() and folder.resolve() == folder, "invalid local result path")
    tree = {}
    for path in [folder, *sorted(folder.rglob("*"))]:
        info = path.lstat()
        require(info.st_uid == os.getuid(), "unowned result file")
        row = [info.st_dev, info.st_ino, info.st_mode]
        if stat.S_ISLNK(info.st_mode):
            row += [os.readlink(path)]
        elif stat.S_ISREG(info.st_mode):
            row += [info.st_size, info.st_mtime_ns, digest_file(path)]
        else:
            require(stat.S_ISDIR(info.st_mode), "special file in result tree")
        tree[path.relative_to(folder).as_posix()] = row
    return tree


def _preview(output, state, args):
    require(args.kind and args.build_id and len(set(args.kind)) == len(args.kind),
            "select a single batch and distinct local results")
    version, kinds = key(args.build_id), sorted(args.kind)
    blockers = _check_references(state, version, kinds)
    if not args.local_only:
        blockers.append("explicit --local-only required")
    for path in (state / "local-retirements").glob("*.json"):
        journal = read(path)
        if journal["state"] != "DONE" and journal["request"]["build_id"] == version:
            blockers.append("resume existing transaction " + path.stem)
    resources = {}
    snapshots = {}
    for kind in kinds:
        folder = output / kind / version
        record = read(_receipt(state, kind, version))
        require(record["state"] == RECORDS[kind][2] and record["release_id"] == version,
                "only completed, owned results can be retired")
        if kind == "image":
            doc = firmware.verify(folder, expected_root=record["manifest_sha256"])
            require(doc["release_id"] == version, "firmware ID differs")
        else:
            _validate_target(folder, record)
        snapshots[kind] = _tree(folder)
        resources[kind] = dict(record_sha256=digest(record), tree_sha256=digest(snapshots[kind]),
                               path=str(folder), entries=len(snapshots[kind]))
    request = dict(output=str(output), build_id=version, resources=resources, blockers=sorted(blockers))
    return request, dict(request=request, trees=snapshots, stages={kind: "pending" for kind in kinds})


def _locations(output, version, kind, tx):
    return output / kind / key(version), output / kind / (".retire-" + sha(tx))


def _remaining(source, staged, expected, phase):
    require(not source.is_symlink() and not staged.is_symlink() and not (source.exists() and staged.exists()),
            "ambiguous retirement locations")
    location = "original" if source.exists() else "staged" if staged.exists() else "absent"
    allowed = {"pending": {"original"}, "moving": {"original", "staged"},
               "deleting": {"staged", "absent"}, "done": {"absent"}}
    require(location in allowed[phase], "retirement location has changed")
    tree = _tree(source if source.exists() else staged) if location != "absent" else {}
    require(tree == expected or (phase in {"deleting", "done"} and
                                 all(expected.get(k) == row for k, row in tree.items())),
            "unexpected files or changes during retirement")
    return dict(stage=phase, location=location, remaining_sha256=digest(tree), entries=len(tree))


def _resume(output, state, tx, journal):
    request = journal["request"]
    require(journal["state"] in {"APPLYING", "FAILED"} and request["output"] == str(output)
            and not request["blockers"] and digest(request) == tx, "invalid or finished retirement journal")
    version = key(request["build_id"])
    kinds = request["resources"].keys()
    require(kinds and kinds <= RECORDS.keys(), "invalid retirement kinds")
    blockers = _check_references(state, version, kinds)
    resources = {}
    for kind, original in request["resources"].items():
        tree = journal["trees"][kind]
        require(digest(tree) == original["tree_sha256"], "retirement inventory differs")
        row = read(_receipt(state, kind, version))
        if row.get("retired_by") == tx and row["state"] == "RETIRED":
            del row["retired_by"]
            row["state"] = RECORDS[kind][2]
        require(original["record_sha256"] == digest(row), "retirement record changed")
        resources[kind] = _remaining(*_locations(output, version, kind, tx), tree, journal["stages"][kind])
    return dict(resume=tx, output=str(output), build_id=version, resources=resources, blockers=blockers)


def _apply(output, state, tx, journal, path):
    version = journal["request"]["build_id"]
    journal["state"] = "APPLYING"
    atomic_json(path, journal)
    try:
        for kind in journal["request"]["resources"]:
            source, staged = _locations(output, version, kind, tx)
            tree = journal["trees"][kind]
            progress = _remaining(source, staged, tree, journal["stages"][kind])
            if progress["location"] == "original":
                journal["stages"][kind] = "moving"
                atomic_json(path, journal)
                require(not staged.exists() and not staged.is_symlink(), "retirement staging conflict")
                source.rename(staged)
            if staged.exists():
                journal["stages"][kind] = "deleting"
                atomic_json(path, journal)
                _remaining(source, staged, tree, "deleting")
                # Only remove recorded entries. A new child will prevent rmdir.
                for name in sorted(tree, key=lambda n: len(Path(n).parts), reverse=True):
                    item = staged / name
                    if item.is_symlink() or item.exists():
                        info = item.lstat()
                        require(item.parent.resolve() == item.parent and
                                [info.st_dev, info.st_ino, info.st_mode] == tree[name][:3],
                                "retirement member changed")
                        if stat.S_ISDIR(info.st_mode):
                            item.rmdir()
                        else:
                            item.unlink()
            receipt = _receipt(state, kind, version)
            atomic_json(receipt, dict(read(receipt), state="RETIRED", retired_by=tx))
            journal["stages"][kind] = "done"
            atomic_json(path, journal)
        journal["state"] = "DONE"
        atomic_json(path, journal)
    except BaseException:
        journal["state"] = "FAILED"
        atomic_json(path, journal)
        raise


def clean_local(output, argv):
    args = _options("clean-local", argv)
    state = _state(output)
    with _guard(state) if args.apply else nullcontext():
        if args.resume is not None:
            require(not any((args.kind, args.build_id, args.local_only)), "cannot expand retirement on resume")
            tx = sha(args.resume)
            path = state / "local-retirements" / (tx + ".json")
            journal = read(path)
            plan = _resume(output, state, tx, journal)
        else:
            plan, journal = _preview(output, state, args)
            tx = digest(plan)
            path = state / "local-retirements" / (tx + ".json")
            require(not path.exists() and not path.is_symlink(), "retirement transaction already exists")
        result = _confirm(dict(plan), args)
        if args.apply:
            secure_child(path.parent)
            _apply(output, state, tx, journal, path)
        return result
