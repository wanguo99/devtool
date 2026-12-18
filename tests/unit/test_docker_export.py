import hashlib
import io
import json
import tarfile
from unittest.mock import patch

from .test_selection import Workspace


class DockerExport(Workspace):
    def test_save_cache_platform_and_tamper(self):
        cfg = b'{"os":"linux","architecture":"arm64"}'
        iid = "sha256:" + hashlib.sha256(cfg).hexdigest()
        tag = "demo:" + iid[7:]
        saves = []

        def docker(action, *args):
            if action == "inspect":
                return json.dumps([dict(Id=iid, Os="linux", Architecture="arm64")])
            if action == "save":
                saves.append(args[-1])
                with tarfile.open(args[1], "w") as tar:
                    manifest = json.dumps([dict(RepoTags=[tag], Config="config")]).encode()
                    for name, data in [("manifest.json", manifest), ("config", cfg)]:
                        item = tarfile.TarInfo(name)
                        item.size = len(data)
                        tar.addfile(item, io.BytesIO(data))

        path = self.root / "demo.tar"
        cmd = ["docker", "export", "--image", iid, "--output", str(path), "--platform"]
        with patch("devtool_core.artifacts.docker.docker", side_effect=docker):
            self.cli(*cmd, "linux/amd64", code=2)
            self.cli(*cmd, "linux/arm64")
            self.cli(*cmd, "linux/arm64")
            self.assertEqual(saves, [tag])
            path.write_bytes(b"corrupt")
            self.cli(*cmd, "linux/arm64")
            self.assertEqual(saves, [tag, tag])
