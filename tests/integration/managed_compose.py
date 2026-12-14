"""Opt-in managed Compose smoke test. Requires local Docker and static cc.

Builds a unique scratch image and operates only its isolated containers.
Run explicitly with PYTHONPATH=src python3 tests/integration/managed_compose.py --run.
An optional --subnet enables an internal bridge, two volumes and a one-shot service.
"""
from __future__ import annotations

import argparse
import copy
import ipaddress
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
#include <fcntl.h>
#include <signal.h>
#include <string.h>
#include <unistd.h>
static void finish(int sig) { _exit(0); }
int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "prepare"))
        return close(open("/data/ready", O_CREAT|O_WRONLY, 0600)) ||
               close(open("/config/ready", O_CREAT|O_WRONLY, 0600));
    if (argc == 2 && !strcmp(argv[1], "verify"))
        return access("/data/ready", R_OK) || access("/config/ready", R_OK);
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
    parser.add_argument("--subnet", type=ipaddress.IPv4Network, help="unused private /26 for the internal test bridge")
    subnet = parser.parse_args().subnet
    if subnet and (subnet.prefixlen != 26 or not subnet.subnet_of(ipaddress.ip_network("172.16.0.0/12"))):
        parser.error("choose an unused /26 within 172.16.0.0/12")
    token = uuid.uuid4().hex
    project = "managed" + token
    name = project + "-worker"
    init = project + "-prepare"
    tag = "devtool-managed-smoke:" + token
    label = "devtool.integration.fixture"
    if worker.inspect("image", tag) or worker.inspect("container", name) or worker.inspect("container", init):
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
        interrupt_check = bool(subnet)

        def trace(*args, **kwargs):
            nonlocal interrupt_check
            if interrupt_check and args[0][:2] == ["docker", "exec"]:
                interrupt_check = False
                raise worker.Rejected("injected first check failure")
            try:
                return original(*args, **kwargs)
            except worker.Rejected:
                print("Failure in", args[0][:2])
                raise

        def local(_, request):
            with patch.object(Path, "home", return_value=home), patch.object(worker, "command", trace):
                return worker.execute(copy.deepcopy(request))

        def copy_files(target, images, missing, key):
            if Path(target.workdir) == root / "second":
                assert missing == {}, "Identical retired content should skip the entire transfer"
            for digest, members in missing.items():
                destination = Path(target.workdir) / "incoming" / key / digest[7:]
                for member in members:
                    path = destination / member
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(images[digest] / member, path)

        def run(operation, *, second=False, **args):
            with patch.object(managed, "_call", local), patch.object(managed, "_send", copy_files):
                return managed.run(operation, root=root / ("second" if second else "instance"),
                                   project=project + ("second" if second else ""), host="test@example.invalid", **args)

        def review(operation, *, second=False):
            plan = run(operation, second=second)
            assert plan["mode"] == "preview"
            return run(operation, second=second, apply=True, expected_revision=plan["revision"],
                       plan_sha256=plan["plan_sha256"])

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
            if subnet:
                graph = spec["compose"]
                graph["networks"] = {"test": {"driver": "bridge", "internal": True,
                                               "ipam": {"config": [{"subnet": str(subnet)}]}}}
                graph["volumes"] = {"data": {}, "config": {}}
                spec["oneshot"] = ["prepare"]
                graph["services"]["prepare"] = {
                    "image": key, "network_mode": "none", "container_name": init, "labels": {label: token},
                    "command": ["prepare"], "volumes": ["data:/data:rw", "config:/config:rw"]}
                check = spec["checks"]["worker"] = ["/worker", "verify"]
                del service["network_mode"]
                service.update(networks={"test": {"ipv4_address": str(subnet[2])}},
                               volumes=["data:/data:ro", "config:/config:ro"],
                               healthcheck={"test": ["CMD", *check], "interval": "1s"},
                               depends_on={"prepare": {"condition": "service_completed_successfully"}})
            candidate = {"spec": spec, "images": {key: layout}, "request_id": token}
            assert run("status")["state"] == "EMPTY"
            assert run("deploy", dry_run=True, **candidate)["blob_bytes"] > 0
            assert not (root / "instance").exists()
            if subnet:
                try:
                    run("deploy", **candidate)
                except worker.Rejected as error:
                    if str(error) != "injected first check failure":
                        raise
                else:
                    raise AssertionError("Expected a failed first activation")
                assert run("status")["pending"] == "deploy"
                def volumes():
                    return [worker.volume_identity(worker.inspect("volume", project + "_" + v))
                            for v in ("data", "config")]
                retained = volumes()
                assert review("recover")["failed"] == token
                assert worker.inspect("network", project + "_test") is None
                candidate["request_id"] = uuid.uuid4().hex
            assert run("deploy", **candidate)["observed_state"] == "READY"
            if subnet:
                assert volumes() == retained
                print("First activation recovered with the same two volumes")
            assert run("deploy", **candidate)["replayed"]
            live = copy.deepcopy(spec)
            live["manifest_sha256"] = uuid.uuid4().hex * 2
            live["compose"]["services"]["worker"]["environment"] = {"FEATURE": "online"}
            updated = run("update", spec=live, images={key: layout})
            assert updated["state"] == updated["observed_state"] == "READY"
            assert updated["previous"] == spec["manifest_sha256"]
            before = worker.inspect("container", name)
            same = dict(live, manifest_sha256=uuid.uuid4().hex * 2)
            unchanged = run("update", spec=same, images={key: layout})
            assert unchanged["unchanged"] and unchanged["current"] == live["manifest_sha256"]
            after = worker.inspect("container", name)
            assert before["Id"] == after["Id"] and before["State"]["StartedAt"] == after["State"]["StartedAt"]
            assert run("rollback")["current"] == spec["manifest_sha256"]
            assert run("stop")["observed_state"] == "STOPPED"
            assert run("start")["observed_state"] == "READY"
            assert run("stop")["observed_state"] == "STOPPED"
            replacement = copy.deepcopy(spec)
            replacement["manifest_sha256"] = uuid.uuid4().hex * 2
            replacement["compose"]["services"]["worker"]["environment"] = {"FEATURE": "changed"}
            assert run("update", spec=replacement, images={key: layout})["state"] == "STAGED"
            assert run("start")["current"] == replacement["manifest_sha256"]
            assert run("rollback")["current"] == spec["manifest_sha256"]
            assert run("stop")["observed_state"] == "STOPPED"
            assert review("clean")["state"] == "RETIRED"
            assert review("restore-retired")["observed_state"] == "READY"
            assert run("stop")["observed_state"] == "STOPPED"
            assert review("clean")["state"] == "RETIRED"
            assert worker.inspect("container", name) is None
            if subnet:
                assert worker.inspect("container", init) is None
                assert worker.inspect("network", project + "_test") is None
                assert all(worker.inspect("volume", project + "_" + v) for v in ("data", "config"))
            else:
                # Force a real import from the retired cache under another project.
                source = root / "instance"
                receipt = (source / "ledger.json").read_bytes()
                assert worker.inspect("image", tag)["Config"]["Labels"].get(label) == token
                docker("image", "rm", tag)
                copied = run("deploy", second=True, cache_from=source, **candidate)
                assert copied["observed_state"] == "READY" and copied["cache_from_bytes"] > 0
                assert (source / "ledger.json").read_bytes() == receipt
                assert run("stop", second=True)["observed_state"] == "STOPPED"
                assert review("clean", second=True)["state"] == "RETIRED"
                assert review("restore-retired")["observed_state"] == "READY"
                assert run("stop")["observed_state"] == "STOPPED"
                assert review("clean")["state"] == "RETIRED"
                print("Retired cache imported with no transfer. Original instance restored.")
            print("Managed Compose isolated lifecycle passed")
        finally:
            for container_name in (name, init):
                container = worker.inspect("container", container_name)
                if container and container["Config"]["Labels"].get(label) == token:
                    docker("container", "rm", "-f", container["Id"])
            ledger = root / "instance" / "ledger.json"
            if subnet and ledger.is_file():
                owner = json.loads(ledger.read_bytes())["owner"]
                for kind, role in (("network", "test"), ("volume", "data"), ("volume", "config")):
                    resource = worker.inspect(kind, project + "_" + role)
                    labels = (resource or {}).get("Labels") or {}
                    if (labels.get(worker.OWNER) == owner and labels.get(worker.COMPOSE + "project") == project
                            and labels.get(worker.COMPOSE + kind) == role):
                        docker(kind, "rm", resource["Id" if kind == "network" else "Name"])
            image = worker.inspect("image", tag)
            if image and image["Config"]["Labels"].get(label) == token:
                docker("image", "rm", tag)


if __name__ == "__main__":
    main()
