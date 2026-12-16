"""Opt in with a local, tagged Linux image containing sh, cat and sleep."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import uuid

from devtool_core.config.device import decode
from devtool_core.delivery.managed_target import operate
from devtool_core.planning.device import plan
from devtool_core.runtime.docker import DOCKER_ACTIONS, DockerExecutor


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
        (root / "docker").mkdir()
        subprocess.run(["docker", "tag", image, tag], check=True)
        try:
            subprocess.run(["docker", "save", "-o", root / "docker/base.tar", tag], check=True)
        finally:
            subprocess.run(["docker", "rmi", tag], check=True)
        setting = root / "shared/options/setting"
        source = root / "target/defaults"
        source.mkdir(parents=True)
        (source / "setting").write_text("before")
        baseline = Path(__file__).resolve().parents[2] / "examples/basic/configs/deploy/deploy-baseline.toml"
        config = tomllib.loads(baseline.read_text())
        config.update(device={"host": "guest@example.invalid"}, tasks={"all": {"dependencies": ["backend", "frontend"]}})
        config["deployment"].update(root=str(root / "control"), project=project, runtime_profile="example",
                                    data_root=str(root / "shared"), public={"DATA": "deployment.data_root"})
        config["tasks"]["defaults"] = tomllib.loads(baseline.with_name("lab.toml").read_text())["tasks"]["defaults"]

        def package():
            with tarfile.open(root / "options.tar.gz", "w:gz") as archive:
                archive.add(source, arcname="options")

        package()
        for module, keys in (("backend", ("init", "server")), ("frontend", ("client",))):
            config["tasks"][module] = dict(requires_files=["options/setting"], services={
                k: dict(image="base", oneshot=k == "init", dependencies=["init"] if k == "server" else [],
                        command="echo prepared >> /data/count" if k == "init" else
                                "cat /data/options/setting > /observed && exec sleep 300",
                        container=dict(network_mode="none", container_name=project + "-" + k,
                                       stop_grace_period="1s", volumes=["${DATA}:/data:rw"])) for k in keys})

        config["tasks"]["backend"]["services"]["server"]["check"] = "test -f /observed"

        def state(name):
            r = run("inspect", "--format", "{{.Id}} {{.State.StartedAt}} {{.State.Status}}", project + "-" + name)
            r.check_returncode()
            return r.stdout.strip().split()

        def execute(action, module=None):
            deployment = plan(decode(config), action, module)
            if action in DOCKER_ACTIONS:
                options = ["-t", "1"] if action in {"stop", "restart"} else []
                assert DockerExecutor.containers(deployment, action, options).run(run.ssh) == 0
            else:
                with contextlib.redirect_stdout(io.StringIO()) as log:
                    assert operate(run, deployment, action, root) == 0
                print(log.getvalue(), end="")
                return log.getvalue()

        try:
            first = execute("install")
            assert "base 已导入" in first and "init 初始化已执行" in first
            assert "client 已启动" in first
            # Replace a module with an independently authored Compose project.
            # Only the project, working directory, service and container names match.
            control = root / "control"
            native = control / "manual.json"
            native.write_text(json.dumps({"name": project, "services": {"client": {
                "container_name": project + "-client", "image": tag, "network_mode": "none",
                "command": ["sleep", "300"], "stop_grace_period": "1s",
            }}}))
            manual = ["docker", "compose", "-f", native, "up", "-d", "--force-recreate", "client"]
            subprocess.run(manual, check=True)
            original = state("client")
            execute("update", "frontend")
            assert state("client")[0] != original[0] and state("client")[2] == "running"
            # Native Compose can also consume the generated file without the engine.
            subprocess.run(["docker", "compose", "-f", control / "compose-frontend.json",
                            "up", "-d", "--force-recreate", "client"], check=True)
            initial, server, client = map(state, ("init", "server", "client"))
            assert setting.read_text() == "before"
            setting.write_text("after")
            (source / "new").write_text("new")
            package()
            execute("install", "defaults")
            assert setting.read_text() == "after"
            (source / "setting").write_text("updated")
            package()
            execute("update", "defaults")
            assert (setting.parent / "new").read_text() == "new"
            assert setting.read_text() == "updated"
            assert list(map(state, ("init", "server", "client"))) == [initial, server, client]
            execute("restart", "frontend")
            assert state("client")[0] == client[0] and state("client")[1] != client[1]
            assert run("exec", project+"-client", "cat", "/observed").stdout == "updated"
            assert state("server") == server
            execute("stop", "frontend")
            stopped = state("client")
            execute("restart")
            assert stopped[2] == "exited" and state("client")[2] == "running"
            assert state("init")[1] != initial[1]
            execute("stop", "frontend")
            assert state("server")[0] == server[0] and state("server")[1] != server[1]
            server = state("server")
            execute("update", "frontend")
            assert state("server") == server
            assert state("client")[0] != stopped[0] and state("client")[1].startswith("0001-")
            updated = execute("update")
            assert "base 复用已有镜像" in updated and "server 已重建并启动" in updated
            assert "client 仅重建，保持停止（created）" in updated
            assert "init 仅重建，保持停止（created）" in updated
            assert state("client")[2] == "created" and state("client")[1].startswith("0001-")
            assert state("server")[2] == "running" and state("server")[0] != server[0]
            assert state("init")[1].startswith("0001-")
            execute("start")
            assert state("client")[2] == "running"
            assert (setting.parent.parent / "count").read_text().count("prepared") >= 2
            execute("ps")
            execute("stop")
            execute("rm")
            assert setting.read_text() == "updated"
            execute("clean")
            assert setting.read_text() == "updated"
            execute("clean", "defaults")
            assert not setting.exists()
        finally:
            for name in ("init", "server", "client"):
                run("rm", "-f", project + "-" + name)
            subprocess.run(["docker", "rmi", tag], check=False)


if __name__ == "__main__":
    main(sys.argv[1])
