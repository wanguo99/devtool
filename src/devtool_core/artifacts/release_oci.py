"""Export one local image and verify its Docker and OCI identities offline."""
from __future__ import annotations

import shutil
import subprocess
import tarfile
import uuid

from ..runtime import run_checked
from ..runtime.docker import DIGEST_IMAGE, docker_identity, image_ref, pull_image_ref
from .archive import read_members
from .identity import digest_file
from .release_files import canonical_digest, read, reference, referenced, require, sha, write


def _blob(digest):
    require(isinstance(digest, str) and digest.startswith("sha256:"), "invalid OCI reference")
    return "blobs/sha256/" + sha(digest[7:])


def _describe(payload, entries, tag, architecture, identity, source_ref):
    """Derive the immutable image description from the complete reachable graph."""
    def metadata(name):
        return read(payload / name, entries[name]["sha256"])

    def resolve(descriptor):
        name = _blob(descriptor["digest"])
        require(type(descriptor["size"]) is int and descriptor["size"] == entries[name]["size"],
                "incorrect OCI descriptor size")
        return name

    image_ref(tag)
    require(metadata("oci-layout") == {"imageLayoutVersion": "1.0.0"}, "unsupported OCI layout")
    index = metadata("index.json")
    descriptor, = index["manifests"]
    labels = descriptor.get("annotations", {})
    require(index["schemaVersion"] == 2 and
            (labels.get("io.containerd.image.name") or labels.get("org.opencontainers.image.ref.name")) == tag,
            "OCI tag or index version differs")
    visited = set()
    while True:
        name = resolve(descriptor)
        require(name not in visited and len(visited) < 9, "cyclic or excessively nested OCI index")
        visited.add(name)
        doc = metadata(name)
        require(doc["schemaVersion"] == 2, "invalid image manifest schema")
        if "manifests" not in doc:
            break
        descriptor, = doc["manifests"]

    config = resolve(doc["config"])
    config_doc = metadata(config)
    require(config_doc["os"] == "linux" and config_doc["architecture"] == architecture,
            "incorrect image architecture")
    layers = [resolve(item) for item in doc["layers"]]
    docker, = metadata("manifest.json")
    require(docker["Config"] == config and docker["RepoTags"] == [tag] and docker["Layers"] == layers,
            "Docker save manifest does not match OCI graph")
    if "repositories" in entries:
        tags = {repo + ":" + label for repo, values in metadata("repositories").items() for label in values}
        require(not tags or tags == {tag}, "unexpected repository tags")
    require({path for path in entries if path.startswith("blobs/")} == visited | {config} | set(layers),
            "OCI blob closure differs")
    identities = {"sha256:" + path.rsplit("/", 1)[1] for path in visited | {config}}
    platform = " linux/" + architecture
    require(identity in {digest + platform for digest in identities}, "OCI image identity differs")
    require((DIGEST_IMAGE.fullmatch(source_ref) or source_ref.startswith("sha256:"))
            and source_ref.rsplit("@", 1)[-1] in identities, "unbound image source")
    return {"manifest_digest": descriptor["digest"], "config_digest": doc["config"]["digest"],
            "config_identity": doc["config"]["digest"] + platform,
            "layers": [{"digest": item["digest"], "size": item["size"]} for item in doc["layers"]]}


def verify_image(root, files, slot, image, architecture):
    prefix = f"oci/{slot}/"
    archive = referenced(root, files, image["archive"], prefix + "archive.json")
    require(archive["schema"] == 1 and archive["kind"] == "docker-oci-save" and
            archive["image"] == image["tag"] and archive["identity"] == image["identity"] and
            archive["config_identity"] == image["config_identity"] and
            canonical_digest(archive) == image["inventory_sha256"], "OCI inventory mismatch")
    entries = {}
    for item in archive["entries"]:
        path = item["path"]
        require(path not in entries and set(item) == {"path", "sha256", "size"}
                and type(item["size"]) is int and item["size"] >= 0, "invalid OCI member")
        require(path in ("oci-layout", "manifest.json", "index.json", "repositories")
                or path == "blobs/sha256/" + sha(item["sha256"]), "invalid OCI member path")
        name = prefix + "payload/" + path
        require(files[name] == item["sha256"] and (root / name).stat().st_size == item["size"],
                "OCI member digest or size differs")
        entries[path] = item
    expected = _describe(root / prefix / "payload", entries, archive["image"], architecture,
                         archive["identity"], image["source_ref"])
    require(all(image[k] == value for k, value in expected.items()), "image declaration differs")
    return {prefix + "archive.json"} | {prefix + "payload/" + name for name in entries}


def _save(directory, tag, architecture, scratch):
    entries = {}
    payload = directory / "payload"
    with scratch.open("xb") as output:
        run_checked(["docker", "save", "--platform", "linux/" + architecture, tag], stdout=output)
    with tarfile.open(scratch) as archive:
        for name, item in sorted(read_members(archive).items()):
            if item.isdir():
                continue
            require(item.isfile(), "invalid Docker save member")
            path = payload / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(item) as source, path.open("xb") as output:
                shutil.copyfileobj(source, output, 1024 * 1024)
            entries[name] = {"path": name, "size": item.size, "sha256": digest_file(path)}
    scratch.unlink()
    return entries


def export_image(root, slot, ref, architecture, build_id, component):
    """Pin the selected ID before saving. Never retag or remove a caller's name."""
    pull_image_ref(ref)
    identity = docker_identity(ref)
    digest, platform = identity.split()
    require(platform == "linux/" + architecture, "incorrect local image platform")
    require(component is not None or DIGEST_IMAGE.fullmatch(ref) or ref == digest,
            "auxiliary image must be pinned by digest")
    source_ref = ref if DIGEST_IMAGE.fullmatch(ref) else digest
    directory = root / "oci" / slot
    directory.mkdir(parents=True)
    tag = "localhost/devtool/" + uuid.uuid4().hex + ":export"
    run_checked(["docker", "tag", digest, tag])
    try:
        require(docker_identity(tag) == identity, "temporary export identity differs")
        entries = _save(directory, tag, architecture, root.parent / (slot + ".tar"))
    finally:
        if docker_identity(tag, missing_ok=True) == identity:
            run_checked(["docker", "image", "rm", tag], stdout=subprocess.DEVNULL)
    details = _describe(directory / "payload", entries, tag, architecture, identity, source_ref)
    archive = dict(schema=1, kind="docker-oci-save", image=tag, identity=identity,
                   config_identity=details["config_identity"], entries=list(entries.values()))
    write(directory / "archive.json", archive)
    if component is None:
        build_id = "fixed-" + canonical_digest(dict(source_ref=source_ref, platform=platform,
                                                   manifest_digest=details["manifest_digest"],
                                                   config_digest=details["config_digest"]))
    return dict(details, tag=tag, identity=identity, component=component, build_id=build_id,
                source_ref=source_ref, archive=reference(root, f"oci/{slot}/archive.json"),
                inventory_sha256=canonical_digest(archive))
