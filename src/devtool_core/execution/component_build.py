"""Invoke one trusted Bash program locally or in an offline builder."""
import getpass
import socket
import os
import subprocess
from ..runtime import external_environment
from ..model import DevtoolError
from ..runtime.output import physical


def execute(config, task, args, command):
    source = physical(config.root / task.source_dir)
    if not source.is_dir():
        raise DevtoolError(f"{task.name}: missing {source}, run source download {task.name}")
    build = physical(config.output / "build" / task.build_dir) if task.build_dir else source
    build.mkdir(parents=True, exist_ok=True)
    shell = ["/bin/bash", "-e", "-o", "pipefail", "-c", command]
    env = dict(config.data.get("env", {}))
    env.update(BUILD_USER=getpass.getuser(), BUILD_HOST=socket.gethostname(),
               BUILD_JOBS=str(getattr(args, "jobs", None) or 1),
               BUILD_PROFILE=getattr(args, "profile", None) or "release")
    if task.builder_image:
        env.update(SOURCE_DIR="/source", BUILD_DIR="/build" if task.build_dir else "/source")
        argv = ["docker", "run", "--rm", "--network=none", "--pull=never",
                "--user", f"{os.getuid()}:{os.getgid()}", "--workdir", "/source",
                "--volume", f"{source}:/source:" + ("ro" if task.build_dir else "rw")]
        if task.build_dir:
            argv.extend(["--volume", f"{build}:/build:rw"])
        for key, value in env.items():
            argv.extend(["--env", f"{key}={value}"])
        argv.extend(["--entrypoint", shell[0], task.builder_image, *shell[1:]])
        status = subprocess.run(argv, cwd=source, env=external_environment()).returncode
    else:
        env.update(SOURCE_DIR=str(source), BUILD_DIR=str(build), DEVTOOL_CONFIG=str(config.path),
                   DEVTOOL_TARGET_ROOT=str(physical(config.output / "target")),
                   DEVTOOL_IMAGE_ROOT=str(physical(config.output / "image")))
        status = subprocess.run(shell, cwd=source, env=external_environment() | env).returncode
    return status, build
