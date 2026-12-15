"""Run explicitly with a local image containing sh, cat and sleep. No network or SSH."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

from devtool_core.config.device import decode
from devtool_core.delivery.managed_target import operate
from devtool_core.planning.device import plan


def run(*args):
    return subprocess.run(["docker", "container", *args], capture_output=True, text=True)


def main(image):
    identity = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", image], text=True).strip()
    project = "test-" + uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        data = root / "data/demo"
        data.mkdir(parents=True)
        setting = data / "setting"
        setting.write_text("before")
        config = dict(device={"host": "guest@example.invalid"},
                      deployment=dict(root=str(root), project=project, runtime_profile="example"),
                      tasks={"all": {"dependencies": ["backend", "frontend"]}})
        for module, keys in (("backend", ("init", "server")), ("frontend", ("client",))):
            config["tasks"][module] = dict(restart="docker container restart --timeout 1", services={
                k: dict(image="base", oneshot=k == "init",
                        command="true" if k == "init" else "cat /data/setting > /observed && exec sleep 300",
                        container=dict(network_mode="none", container_name=project + "-" + k,
                                       volumes=["./data/demo:/data:ro"])) for k in keys})
        decoded = decode(config)
        doc = plan(decoded, "install").render({"base": identity}, test_only=False, offline_only=False)
        file = root / "compose.json"
        file.write_text(json.dumps(doc))
        compose = ["docker", "compose", "-p", project, "-f", file]

        def state(name):
            r = run("inspect", "--format", "{{.Id}} {{.State.StartedAt}} {{.State.Status}}", project + "-" + name)
            r.check_returncode()
            return r.stdout.strip().split()

        try:
            subprocess.run([*compose, "up", "-d", "--pull", "never"], check=True)
            for _ in range(60):
                if state("init")[2] == "exited" and run("exec", project+"-client", "cat", "/observed").stdout == "before":
                    break
                time.sleep(0.2)
            else:
                raise AssertionError("sample services did not initialize")
            initial, server, client = map(state, ("init", "server", "client"))
            setting.write_text("after")
            assert operate(run, plan(decoded, "restart", "frontend"), "restart") == 0
            assert state("client")[0] == client[0] and state("client")[1] != client[1]
            assert run("exec", project+"-client", "cat", "/observed").stdout == "after"
            assert state("server") == server
            run("stop", "-t", "1", client[0]).check_returncode()
            stopped = state("client")
            assert operate(run, plan(decoded, "restart"), "restart") == 0
            assert state("client") == stopped and stopped[2] == "exited"
            assert state("init") == initial
            assert state("server")[0] == server[0] and state("server")[1] != server[1]
        finally:
            subprocess.run([*compose, "down", "-t", "1"], check=True)


if __name__ == "__main__":
    main(sys.argv[1])
