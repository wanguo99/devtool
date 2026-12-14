"""Execute the component operations compiled by the project loader and planner."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from ..artifacts import firmware
from ..artifacts.snapshot import digest, observe
from ..model import DevtoolError
from ..runtime import external_environment
from ..runtime.output import output_root, secure_child
from .component_build import build_component, capture, checked, image, inputs, key, layer_digest, lock, require
from .state import atomic_json
from .releases import protect


def candidate(job, output, build_id=None, *, verification=None):
    result = firmware.candidate(output, profile_sha256=job["profile_sha256"], build_id=build_id,
                                verification=verification)
    if not build_id:
        directory = output / "image" / key(result["release_id"])
        sources = checked(directory / "sources.json")["components"]
        seen = {}
        for spec in job["components"].values():
            recorded_inputs = sources.get(spec["task"])
            if recorded_inputs is None:
                continue  # retained member of a verified partial update
            require(recorded_inputs.keys() == set(spec["inputs"]), "candidate input set differs")
            for task, recorded in recorded_inputs.items():
                require(task in job["sources"], "unexpected candidate source")
                if task not in seen:
                    seen[task] = observe(Path(job["root"]), task, job["sources"][task])
                require(recorded == seen[task], "candidate source changed: " + task)
    return result


def select(project, build_id=None, *, verification=None):
    require(project.components, "project has no component declarations")
    job = dict(project.components, root=str(project.root),
               profile_sha256=hashlib.sha256(project.effective_config).hexdigest())
    return candidate(job, output_root(project.root), build_id, verification=verification)


def pairs(items):
    values = {}
    for pair in items:
        name, sep, value = pair.partition("=")
        require(sep and value and key(name) not in values, "expected distinct member=value arguments")
        values[name] = value
    return values


def previous(job, output, slot=None):
    """Use only earlier receipts of this build profile. Never skip a failed target batch."""
    directory = output / "state"
    started = checked(directory / "firmware" / job["build_id"] / "attempt.json")["started_at_ns"]
    records = []
    for path in directory.glob("targets/*/batch.json" if slot else "firmware/*/attempt.json"):
        row = checked(path)
        if (row["profile_sha256"] != job["profile_sha256"] or row.get("artifact_profile") != job["profile"]
                or row["started_at_ns"] >= started):
            continue
        require(key(row["release_id"]) == path.parent.name, "receipt identity differs")
        if slot:
            if slot in row["slots"]:
                records.append(row)
        elif row["state"] == "SEALED" and row["scope"] == "complete":
            records.append(row)
    require(records, "no matching target or complete parent; run a full build first")
    records.sort(key=lambda r: r["started_at_ns"], reverse=True)
    require(len(records) == 1 or records[0]["started_at_ns"] != records[1]["started_at_ns"],
            "ambiguous build receipts; run a full build")
    return records[0]


def target_path(job, output, slot):
    path = Path(job["components"][slot]["output_dir"])
    if not job.get("image_only"):
        return output / path
    batch = previous(job, output, slot)
    require(batch["state"] == "COMPLETE", "latest target batch incomplete; run build")
    target = output.joinpath("target", batch["release_id"], *path.parts[2:])
    row = checked(target / ".devtool-target.json")
    require(row["build_id"] == batch["release_id"] and digest(row) == batch["targets"][slot],
            "target receipt differs from build batch")
    return target


def package(job, work, output, explicit, argv):
    build_id = job["build_id"]
    fw = job["firmware"]
    args = argparse.ArgumentParser(prog="build --image-only", allow_abbrev=False)
    for name in ("target", "reuse", "reuse-root"):
        args.add_argument("--" + name, action="append", default=[])
    args.add_argument("--retain-from", type=Path)
    args.add_argument("--retain-root")
    args = args.parse_args(argv)
    reuse, targets = pairs(args.reuse), pairs(args.target)
    roots = pairs(args.reuse_root)
    require(reuse.keys() == roots.keys(), "each reused member requires an approved root")
    require(not targets.keys() & reuse.keys(), "duplicate image slot")
    require(not explicit or targets or reuse, "explicit target or sealed input required")
    if not explicit:
        targets = {k: target_path(job, output, k) for k in job.get("slots", job["components"])}
        if job.get("partial"):
            parent = previous(job, output)
            args.retain_from = output / "image" / parent["release_id"]
            args.retain_root = parent["manifest_sha256"]
    require(bool(args.retain_root) == bool(args.retain_from), "parent and root must be supplied together")
    require(targets.keys() <= job["components"].keys(), "unknown target key")
    refs = {} if args.retain_from else {k: v for k, v in job["auxiliary"].items() if k not in reuse}
    layers = {}
    for slot, spec in job["components"].items():
        src = spec["primary"]
        inputs(job, work, [src])
        layers[slot] = layer_digest(work / "inputs" / src / "tree", spec["image_inputs"])
    components = {}
    temporary = []
    try:
        for slot, path in targets.items():
            target = Path(path).absolute()
            tag, row = image(job, work, target, slot, layers[slot])
            refs[slot] = tag
            temporary.append(tag)
            components[slot] = row
        result = firmware.seal(output, build_id, deployment=job["deployment"], firmware=fw,
                            architecture=fw["architecture"], platform=fw["platform"],
                            profile_sha256=job["profile_sha256"], images=refs, components=components,
                            reuse={k: Path(v) for k, v in reuse.items()}, reuse_roots=roots,
                            retain_from=args.retain_from, retain_root=args.retain_root,
                            test_only=any(v["test_only"] for v in job["components"].values()),
                            expected_layers=layers,
                            expected_bases={k: v["base_image"] for k, v in job["components"].items()},
                            expected_auxiliary=job["auxiliary"])
        return dict(result, path=str(output / "image" / build_id))
    finally:
        for tag in temporary:
            subprocess.run(["docker", "image", "rm", tag], env=external_environment(),
                           stdout=subprocess.DEVNULL, check=False)


def begin(output, job, work):
    """Reserve an ID exactly once. No earlier candidate can mask a subsequent failure."""
    value = dict(profile_sha256=job["profile_sha256"], release_id=job["build_id"],
                 artifact_profile=job["profile"],
                 slots=[job["operations"][op] for op in job["selected"] if op in job["operations"]],
                 started_at_ns=time.time_ns(), state="BUILDING", operation=work.parent.name)
    if any(op in job["selected"] for op in ("build.image", "reimage")):
        parent = secure_child(output / "state" / "firmware") / key(job["build_id"])
        parent.mkdir(mode=0o700)
        atomic_json(parent / "attempt.json", value)
    if any(op in job["operations"] for op in job["selected"]):
        parent = secure_child(output / "state" / "targets") / key(job["build_id"])
        parent.mkdir(mode=0o700)
        atomic_json(parent / "batch.json", dict(value, targets={}))
        capture(job, work)


def fail(output, job, directory):
    for kind, name in (("targets", "batch.json"), ("firmware", "attempt.json")):
        path = output / "state" / kind / job["build_id"] / name
        if path.exists():
            record = checked(path)
            if record.get("operation") == directory.name and record.get("state") == "BUILDING":
                atomic_json(path, dict(record, state="FAILED"))


def execute(job, task, argv, work):
    output = output_root(Path(job["root"]))
    if task in job["operations"]:
        slot = job["operations"][task]
        build_component(job, work, output, slot, argv)
        batch = output / "state" / "targets" / job["build_id"] / "batch.json"
        row = checked(batch)
        target = output / job["components"][slot]["output_dir"]
        row["targets"][slot] = digest(checked(target / ".devtool-target.json"))
        if len(row["targets"]) == len(set(job["selected"]) & job["operations"].keys()):
            row["state"] = "COMPLETE"
        atomic_json(batch, row)
        return
    action = job["actions"][task]
    argv = argv[1:]
    if action in ("seal", "reimage"):
        packaging = job.get("packaging", argv)
        return package(job, work, output, bool(packaging), packaging)
    if action == "describe-members":
        return {k: job[k] for k in ("components", "auxiliary", "firmware", "sources")}
    if action == "source-lock":
        from .source_lock import command
        return command(job, argv)
    if action in ("clean-local", "release-local-reference"):
        from . import releases
        return (releases.clean_local if action == "clean-local" else releases.release_local_reference)(output, argv)
    parser = argparse.ArgumentParser(prog=action, allow_abbrev=False)
    if action == "verify-firmware":
        parser.add_argument("path", type=Path)
        parser.add_argument("--expected-root", required=True)
        parser.add_argument("--purpose", choices=("inspect", "install", "update"), default="inspect")
        parser.add_argument("--existing", type=Path)
        parser.add_argument("--existing-root")
        args = vars(parser.parse_args(argv))
        return firmware.verify(args.pop("path"), **args)
    parser.add_argument("--build-id", required=action == "protect-firmware")
    if action == "candidate":
        return candidate(job, output, parser.parse_args(argv).build_id)
    if action == "protect-firmware":
        parser.add_argument("--local-only", action="store_true")
        parser.add_argument("--reference", required=True)
        return protect(output, **vars(parser.parse_args(argv)))
    raise DevtoolError("unknown component operation")


def main(argv=None):
    path, task, *args = sys.argv[1:] if argv is None else argv
    def interrupt(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    try:
        config = Path(path)
        job = checked(config)
        require(task in job["selected"], "undeclared component operation")
        work = config.parent / "component-work"
        if "build_id" in job:
            output = output_root(Path(job["root"]))
            with lock(output / "state" / "locks" / "releases.lock", shared=True):
                if not work.exists():
                    work.mkdir(mode=0o700)
                    begin(output, job, work)
                result = execute(job, task, args, work)
        else:
            result = execute(job, task, args, work)
        if result is not None:
            print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError, DevtoolError) as exc:
        print("component operation failed:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
