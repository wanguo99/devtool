"""Opt-in managed Compose smoke test. Requires local Docker and static cc.

Builds a unique scratch image and operates only its isolated, unnetworked
container. Run explicitly with PYTHONPATH=src python3 tests/integration/managed_compose.py --run.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import uuid
from unittest.mock import patch

from devtool_core.delivery import managed, managed_target as worker


PROGRAM = """
#include <signal.h>
#include <unistd.h>
static void finish(int sig) { _exit(0); }
int main(int argc, char **argv) {
    if (argc == 2) return 0;
    signal(SIGTERM, finish);
    for (;;) pause();
}
"""


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], check=True, text=True, **kwargs)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="store_true", required=True)
    parser.parse_args()
    token = uuid.uuid4().hex
    project = "managed" + token
    name = project + "-worker"
    tag = "devtool-managed-smoke:" + token
    label = "devtool.integration.fixture"
    if worker.inspect("image", tag) or worker.inspect("container", name):
        raise RuntimeError("Smoke fixture already exists")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="devtool-managed-") as tmp:
        root = Path(tmp)
        home = root / "home"
        home.mkdir()
        context = root / "context"
        context.mkdir()
        subprocess.run(["cc", "-x", "c", "-static", "-o", str(context / "worker"), "-"],
                       input=PROGRAM, text=True, check=True)
        (context / "Dockerfile").write_text(
            'FROM scratch\nCOPY worker /worker\nENTRYPOINT ["/worker"]\n')
        original = worker.command

        def trace(*args, **kwargs):
            try:
                return original(*args, **kwargs)
            except worker.Rejected:
                print("Failure in", args[0][:2])
                raise

        def local(_, request):
            with patch.object(Path, "home", return_value=home), patch.object(worker, "command", trace):
                return worker.execute(copy.deepcopy(request))

        def copy_files(target, images, missing, key):
            for digest, members in missing.items():
                destination = Path(target.workdir) / "incoming" / key / digest[7:]
                for member in members:
                    path = destination / member
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(images[digest] / member, path)

        def run(operation, **args):
            with patch.object(managed, "_call", local), patch.object(managed, "_send", copy_files):
                return managed.run(operation, root=root / "instance", project=project, host="test@example.invalid",
                                   **args)

        def review(operation):
            plan = run(operation)
            assert plan["mode"] == "preview"
            return run(operation, apply=True, expected_revision=plan["revision"], plan_sha256=plan["plan_sha256"])

        try:
            docker("build", "--network=none", "--pull=false", "--provenance=false", "--quiet",
                   "--label", label + "=" + token, "-t", tag, str(context))
            layout = root / "layout"
            layout.mkdir()
            archive = root / "image.tar"
            docker("image", "save", "-o", str(archive), tag)
            subprocess.run(["tar", "-xf", str(archive), "-C", str(layout)], check=True)
            key = "sha256:" + json.loads((layout / "manifest.json").read_text())[0]["Config"].split("/")[-1]
            image = worker.inspect("image", tag)
            if not image or image["Config"]["Labels"].get(label) != token:
                raise RuntimeError("Fixture image changed before load")
            docker("image", "rm", tag)
            service = {"image": key, "network_mode": "none", "container_name": name, "labels": {label: token}}
            spec = {"manifest_sha256": token * 2, "compose": {"services": {"worker": service}},
                    "checks": {"worker": ["/worker", "check"]}}
            candidate = {"spec": spec, "images": {key: layout}, "request_id": token}
            assert run("status")["state"] == "EMPTY"
            assert run("deploy", dry_run=True, **candidate)["blob_bytes"] > 0
            assert not (root / "instance").exists()
            assert run("deploy", **candidate)["observed_state"] == "READY"
            assert run("deploy", **candidate)["replayed"]
            assert run("stop")["observed_state"] == "STOPPED"
            assert run("start")["observed_state"] == "READY"
            assert run("stop")["observed_state"] == "STOPPED"
            replacement = copy.deepcopy(spec)
            replacement["manifest_sha256"] = uuid.uuid4().hex * 2
            replacement["compose"]["services"]["worker"]["environment"] = {"FEATURE": "changed"}
            assert run("update", spec=replacement)["state"] == "STAGED"
            assert run("start")["current"] == replacement["manifest_sha256"]
            assert run("rollback")["current"] == spec["manifest_sha256"]
            assert run("stop")["observed_state"] == "STOPPED"
            assert review("clean")["state"] == "RETIRED"
            assert review("restore-retired")["observed_state"] == "READY"
            assert run("stop")["observed_state"] == "STOPPED"
            assert review("clean")["state"] == "RETIRED"
            assert worker.inspect("container", name) is None
            print("Managed Compose isolated lifecycle passed")
        finally:
            container = worker.inspect("container", name)
            if container and container["Config"]["Labels"].get(label) == token:
                docker("container", "rm", "-f", container["Id"])
            image = worker.inspect("image", tag)
            if image and image["Config"]["Labels"].get(label) == token:
                docker("image", "rm", tag)


if __name__ == "__main__":
    main()
