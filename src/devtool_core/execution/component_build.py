"""Per-operation source capture and isolated, single-writer component invocation."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

from ..artifacts.snapshot import digest, inventory, observe
from ..model import DevtoolError
from ..runtime import external_environment
from ..runtime.output import secure_child, output_root
from .state import atomic_json


def require(ok, reason):
    if not ok:
        raise DevtoolError(reason)


def key(text):
    require(isinstance(text, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", text),
            "invalid release or component name")
    return text


@contextmanager
def lock(path, *, shared=False):
    secure_child(path.parent)
    fd = os.open(path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    with os.fdopen(fd, "r+b") as file:
        fcntl.flock(file, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield


def checked(path):
    require(path.is_file() and path.resolve() == path, f"invalid receipt {path.name}")
    return json.loads(path.read_bytes())


def inputs(job, work, keys):
    """One frozen copy per selected source, shared by all operations in this batch."""
    rows = {}
    for name in keys:
        folder = work / "inputs" / key(name)
        record = folder / "identity.json"
        if not record.exists():
            row = observe(Path(job["root"]), name, job["sources"][name], folder / "tree")
            atomic_json(record, row)
        rows[name] = checked(record)
    return rows


def capture(job, work):
    selected = {job["operations"][op] for op in job["selected"] if op in job["operations"]}
    names = sorted({name for slot in selected for name in job["components"][slot]["inputs"]})
    return inputs(job, work, names)


def docker(*argv):
    return subprocess.check_output(["docker", *argv], text=True, env=external_environment()).strip()


def inspect(ref):
    return json.loads(docker("image", "inspect", ref))[0]


def mount(src, dst, readonly=True):
    require("," not in str(src) and src.resolve() == src and src.is_dir(), "unsafe component mount")
    return ["--mount", f"type=bind,src={src},dst={dst}" + (",readonly" if readonly else "")]


def run_builder(job, work, component, build, export, argv, revision):
    builder = inspect(component["builder_image"])
    require(builder["Os"] == "linux" and not builder["Config"].get("Volumes"), "unsupported builder")
    primary = component["primary"]
    token = uuid.uuid4().hex
    name = "devtool-build-" + token
    args = ["docker", "create", "--name", name, "--label", "devtool.operation=" + token,
            "--pull", "never", "--init", "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:rw,exec,mode=1777",
            "--user", f"{os.getuid()}:{os.getgid()}", "--env", "HOME=/tmp",
            "--env", "PYTHONDONTWRITEBYTECODE=1", "--env", "BUILDER_IMAGE_ID=" + builder["Id"],
            "--env", "SOURCE_REVISION=" + revision, "--env", "BUILD_DIR=/work/build",
            "--env", "OUTPUT_DIR=/work/export/result", "--env", "DEPS_DIR=/inputs/deps"]
    if job["profile"]:
        args.extend(["--env", "ARTIFACT_PROFILE=" + job["profile"]])
    if "jobs" in job:
        args.extend(["--env", "BUILD_JOBS=" + job["jobs"]])
    for name_in in component["inputs"]:
        dest = "/inputs/component" if name_in == primary else "/inputs/deps/" + name_in.split(".")[-1]
        args.extend(mount(work / "inputs" / name_in / "tree", dest))
    args.extend(mount(build, "/work/build", False))
    args.extend(mount(export, "/work/export", False))
    args += ["--workdir", "/inputs/component", "--entrypoint", argv[0], builder["Id"], *argv[1:]]
    marker = output_root(Path(job["root"])) / "state" / "component-locks" / (digest(str(build)) + ".writer")
    require(not marker.exists(), "previous builder outcome unknown, inspect the recorded container before retrying")
    with marker.open("x") as writer:
        writer.write(name + "\n")
    env = external_environment()
    try:
        cid = subprocess.check_output(args, text=True, env=env).strip()
        require(re.fullmatch("[a-f0-9]{64}", cid), "unexpected builder container ID")
        subprocess.run(["docker", "start", "--attach", cid], env=env, check=True)
        require(docker("inspect", "--format", "{{.State.ExitCode}}", cid) == "0", "component failed")
    finally:
        # Never release a writable tree to another run when the daemon cannot confirm cleanup.
        ids = docker("ps", "--all", "--quiet", "--no-trunc", "--filter", "label=devtool.operation=" + token)
        if ids:
            require(re.fullmatch("[a-f0-9]{64}", ids), "ambiguous builder owner")
            docker("rm", "--force", ids)
        marker.unlink()
    return builder["Id"]


def compile_identity(component, work, sources):
    """Only explicitly declared runtime inputs may differ when repackaging."""
    primary = component["primary"]
    if not component["runtime_only"]:
        return digest(sources)
    excluded = tuple(component["runtime_only"])
    tree = work / "inputs" / primary / "tree"
    entries = inventory(tree)
    files = {name: value for name, value in entries.items() if value["type"] != "directory"
             and not any(name == path or name.startswith(path + "/") for path in excluded)}
    return digest({**sources, primary: dict(files=files, gitlinks=sources[primary]["gitlinks"])})


def build_component(job, work, output, slot, argv):
    component = job["components"][slot]
    build = secure_child(output / component["build_dir"])
    target = output / component["output_dir"]
    secure_child(target.parent)
    require(not target.exists() and not target.is_symlink(), "target already exists")
    sources = inputs(job, work, component["inputs"])
    revision = sources[component["primary"]]["head"]
    with lock(output / "state" / "component-locks" / digest(str(build))), \
            tempfile.TemporaryDirectory(dir=target.parent, prefix=".export-") as tmp:
        builder = run_builder(job, work, component, build, Path(tmp), argv, revision)
        result = Path(tmp) / "result"
        entries = inventory(result)
        require(any(row["type"] == "file" for row in entries.values()), "empty component result")
        for name, row in entries.items():
            if row["type"] == "file":
                require((result / name).stat().st_nlink == 1, "mutable hard-linked component result")
            elif row["type"] == "link":
                require((result / name).exists(), "dangling component link")
        record = dict(component=component["task"], build_id=job["build_id"], slot=slot,
                      target_sha256=digest(entries), compile_sha256=compile_identity(component, work, sources),
                      sources=sources, test_only=component["test_only"],
                      artifact_profile=job["profile"], compiler_image=builder, base_image=component["base_image"],
                      architecture=job["firmware"]["architecture"], platform=job["firmware"]["platform"],
                      argv=list(argv), profile_sha256=job["profile_sha256"])
        atomic_json(result / ".devtool-target.json", record)
        os.rename(result, target)
        print(json.dumps({"target": str(target), "receipt_sha256": digest(record)}))


def read_target(target, component, job, slot):
    row = checked(target / ".devtool-target.json")
    entries = inventory(target)
    del entries[".devtool-target.json"]
    require(row["target_sha256"] == digest(entries) and row["slot"] == slot
            and row["component"] == component["task"] and row["base_image"] == component["base_image"]
            and row["architecture"] == job["firmware"]["architecture"]
            and row["platform"] == job["firmware"]["platform"], "target identity or inventory differs")
    require(row["test_only"] or not component["test_only"], "target test scope differs")
    return row


def layer_digest(tree, paths):
    """Hash exactly the declared inputs from the frozen component checkout."""
    selected = []
    for name in paths:
        path = tree / name
        require(path.resolve() == path and path.is_relative_to(tree) and path.exists(),
                "missing or unsafe image input: " + name)
        selected.append(path)
        if path.is_dir():
            selected.extend(path.rglob("*"))
    entries = inventory(tree, selected)
    for name, row in entries.items():
        require(row["type"] != "link" and not row.get("mode", 0) & 0o6000, "unsafe image input")
        if row["type"] == "file":
            with (tree / name).open("rb") as data:
                require(data.read(4) != b"\x7fELF", "image input contains executable binary")
    return digest(entries)


def image(job, work, target, slot, expected_layer):
    component = job["components"][slot]
    row = read_target(target, component, job, slot)
    src = component["primary"]
    frozen = inputs(job, work, component["inputs"])
    source = frozen[src]
    if job.get("image_only"):
        require(row["profile_sha256"] == job["profile_sha256"]
                and row["compiler_image"] == inspect(component["builder_image"])["Id"]
                and row.get("compile_sha256") == compile_identity(component, work, frozen),
                "target build inputs differ; run build")
    require(row["artifact_profile"] == job["profile"], "target artifact profile differs")
    tree = work / "inputs" / src / "tree"
    tag = "devtool-local:" + uuid.uuid4().hex
    env = external_environment()
    env.update(SOURCE_REVISION=row["sources"][src]["head"], BUILDER_IMAGE_ID=row["compiler_image"],
               TARGET_DIR=str(target), BASE_IMAGE=component["base_image"], IMAGE_REF=tag,
               ARTIFACT_PROFILE=job["profile"])
    try:
        subprocess.run(component["image"], cwd=tree, env=env, check=True)
        require(layer_digest(tree, component["image_inputs"]) == expected_layer, "image inputs changed")
        require(read_target(target, component, job, slot) == row, "component output changed during image build")
        descriptor = inspect(tag)
        require(descriptor["Architecture"] == job["firmware"]["architecture"], "wrong image architecture")
    except BaseException:
        subprocess.run(["docker", "image", "rm", tag], env=env, capture_output=True)
        raise
    if row["sources"] != frozen:
        row.update(build_sources=row["sources"], sources=frozen)
    row.update(runtime_layer_sha256=expected_layer, image_source_sha256=source["sha256"])
    return tag, row
