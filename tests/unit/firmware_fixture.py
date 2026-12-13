"""One deterministic Linux image for testing the actual portable release writer."""
from contextlib import contextmanager
import hashlib
import io
import json
import tarfile
from unittest.mock import MagicMock, patch


def encoded(value):
    return json.dumps(value, sort_keys=True).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


CONFIG = encoded({"architecture": "arm64", "os": "linux"})
IMAGE = "sha256:" + sha(CONFIG)


def save(stream, tag):
    files = {"oci-layout": encoded({"imageLayoutVersion": "1.0.0"})}

    def blob(data):
        name = "blobs/sha256/" + sha(data)
        files[name] = data
        return {"digest": "sha256:" + sha(data), "size": len(data)}, name

    config, config_path = blob(CONFIG)
    layer, layer_path = blob(b"data")
    manifest, _ = blob(encoded({"schemaVersion": 2, "config": config, "layers": [layer]}))
    manifest["annotations"] = {"io.containerd.image.name": tag}
    files["index.json"] = encoded({"schemaVersion": 2, "manifests": [manifest]})
    files["manifest.json"] = encoded([{"Config": config_path, "Layers": [layer_path], "RepoTags": [tag]}])
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for path, content in files.items():
            item = tarfile.TarInfo(path)
            item.size = len(content)
            archive.addfile(item, io.BytesIO(content))


@contextmanager
def local_docker():
    def command(argv, **kwargs):
        assert argv[0] == "docker"
        assert argv[1:3] == ["tag", IMAGE] or argv[1:3] == ["image", "rm"]

    def process(argv, **kwargs):
        assert argv[:2] == ["docker", "save"]
        proc = MagicMock()
        proc.__enter__.return_value = proc
        proc.stdout = io.BytesIO()
        save(proc.stdout, argv[-1])
        proc.stdout.seek(0)
        proc.wait.return_value = 0
        return proc

    with (patch("devtool_core.artifacts.release_oci.docker_identity", return_value=IMAGE + " linux/arm64"),
          patch("devtool_core.artifacts.release_oci.run_checked", side_effect=command),
          patch("devtool_core.artifacts.release_oci.subprocess.Popen", side_effect=process)):
        yield
