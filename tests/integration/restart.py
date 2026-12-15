"""Opt in with a local, tagged Linux image containing sh, cat and sleep."""
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import uuid

from devtool_core.config.device import decode
from devtool_core.delivery.managed_target import operate
from devtool_core.planning.device import plan


def run(*args, data=None):
    argv = ["sh", "-c", args[0]] if len(args) == 1 else ["docker", "container", *args]
    return subprocess.run(argv, capture_output=True, text=True, input=data)


def main(image):
    project = "test-" + uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        ssh = root / "ssh"
        ssh.write_text('#!/bin/sh\nif [ "$1" = -- ]; then shift 2; else shift 3; fi\nexec sh -c "$*"\n')
        ssh.chmod(0o700)
        run.ssh = [str(ssh), "--", "user@host.invalid"]
        tag = project + ":test"
        subprocess.run(["docker", "tag", image, tag], check=True)
        try:
            subprocess.run(["docker", "save", "-o", root / "base.tar", tag], check=True)
        finally:
            subprocess.run(["docker", "rmi", tag], check=True)
        setting = root / "data/demo/setting"
        setting.parent.mkdir(parents=True)
        setting.write_text("before")
        baseline = Path(__file__).resolve().parents[2] / "examples/basic/configs/deploy/deploy-baseline.toml"
        config = tomllib.loads(baseline.read_text())
        config.update(device={"host": "guest@example.invalid"}, tasks={"all": {"dependencies": ["backend", "frontend"]}})
        config["deployment"].update(root=str(root), project=project, runtime_profile="example")
        for module, keys in (("backend", ("init", "server")), ("frontend", ("client",))):
            config["tasks"][module] = dict(services={
                k: dict(image="base", oneshot=k == "init", dependencies=["init"] if k == "server" else [],
                        command="echo prepared >> /data/count" if k == "init" else
                                "cat /data/setting > /observed && exec sleep 300",
                        container=dict(network_mode="none", container_name=project + "-" + k,
                                       stop_grace_period="1s", volumes=["./data/demo:/data:rw"])) for k in keys})

        def state(name):
            r = run("inspect", "--format", "{{.Id}} {{.State.StartedAt}} {{.State.Status}}", project + "-" + name)
            r.check_returncode()
            return r.stdout.strip().split()

        def execute(action, module=None):
            assert operate(run, plan(decode(config), action, module), action, root) == 0

        try:
            execute("install")
            initial, server, client = map(state, ("init", "server", "client"))
            setting.write_text("after")
            execute("restart", "frontend")
            assert state("client")[0] == client[0] and state("client")[1] != client[1]
            assert run("exec", project+"-client", "cat", "/observed").stdout == "after"
            assert state("server") == server
            execute("stop", "frontend")
            stopped = state("client")
            execute("restart")
            assert state("client") == stopped and stopped[2] == "exited"
            assert state("init") == initial
            assert state("server")[0] == server[0] and state("server")[1] != server[1]
            server = state("server")
            execute("update", "frontend")
            assert state("server") == server
            assert state("client")[0] != stopped[0] and state("client")[1].startswith("0001-")
            execute("update")
            assert state("client")[2] == "created" and state("client")[1].startswith("0001-")
            assert state("server")[2] == "running" and state("server")[0] != server[0]
            assert state("init")[1].startswith("0001-")
            execute("start")
            assert state("client")[2] == "running"
            assert (setting.parent / "count").read_text() == "prepared\n"
            execute("status")
            execute("stop")
            execute("clean")
        finally:
            for name in ("init", "server", "client"):
                run("rm", "-f", project + "-" + name)
            subprocess.run(["docker", "rmi", tag], check=False)


if __name__ == "__main__":
    main(sys.argv[1])
