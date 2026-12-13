"""Export one local image and verify its Docker and OCI identities offline."""
from __future__ import annotations

import hashlib
import subprocess
import tarfile
import uuid

from ..model import DevtoolError
from ..runtime import external_environment, run_checked
from ..runtime.docker import DIGEST_IMAGE, docker_identity, image_ref, pull_image_ref
from .archive import MAX_MEMBERS, member_name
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


def verify_image(root, files, slot, image, architecture, payloads=None):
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
    if payloads is not None:
        folder = root / prefix / "payload"
        index, = read(folder / "index.json", entries["index.json"]["sha256"])["manifests"]
        payloads[folder] = dict(config=image["config_digest"], tag=image["tag"], index=index["digest"],
                                entries={name: [item["sha256"], item["size"]] for name, item in entries.items()},
                                layers=[_blob(item["digest"]) for item in image["layers"]])
    return {prefix + "archive.json"} | {prefix + "payload/" + name for name in entries}


def _extract(stream, payload):
    """Read docker save once. Check every name before creating anything on disk."""
    entries, names = {}, set()
    with tarfile.open(fileobj=stream, mode="r|*", bufsize=1024 * 1024) as archive:
        for item in archive:
            name = member_name(item.name)
            require(name not in names and len(names) < MAX_MEMBERS and not item.mode & 0o7000,
                    "duplicate, excessive or unsafe Docker save member")
            names.add(name)
            if item.isdir():
                continue
            require(item.isfile() and item.size >= 0, "invalid Docker save member")
            require(name in {"manifest.json", "repositories", "index.json", "oci-layout"}
                    or name.startswith("blobs/sha256/"), "unexpected Docker save member")
            path = payload / name
            path.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            with archive.extractfile(item) as source, path.open("xb") as output:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    output.write(chunk)
                require(output.tell() == item.size, "truncated Docker save member")
            if name.startswith("blobs/"):
                require(name == "blobs/sha256/" + digest.hexdigest(), "incorrect Docker save blob")
            entries[name] = {"path": name, "size": item.size, "sha256": digest.hexdigest()}
    return dict(sorted(entries.items()))


def _save(directory, tag, architecture):
    argv = ["docker", "save", "--platform", "linux/" + architecture, tag]
    with subprocess.Popen(argv, stdout=subprocess.PIPE, env=external_environment()) as proc:
        try:
            entries = _extract(proc.stdout, directory / "payload")
            # Drain trailing tar padding before waiting for the writer.
            while proc.stdout.read(1024 * 1024):
                pass
            require(proc.wait() == 0, "Docker save failed")
            return entries
        except BaseException:
            if proc.poll() is None:
                proc.kill()
            raise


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
        try:
            entries = _save(directory, tag, architecture)
        except (tarfile.TarError, EOFError) as exc:
            raise DevtoolError("invalid or truncated Docker save stream") from exc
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
