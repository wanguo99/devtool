"""Invoke one trusted Bash program locally or in an offline builder."""
import getpass
import os
import signal
import socket
import subprocess
from ..runtime import external_environment
from ..model import DevtoolError
from ..runtime.output import physical
from .host import run_host


def _remove_builder(cid, options):
    try:
        result = subprocess.run(["docker", "rm", "--force", cid], capture_output=True,
                                text=True, timeout=15, **options)
    except subprocess.TimeoutExpired:
        raise DevtoolError(f"timed out removing builder {cid}") from None
    if result.returncode and "No such container" not in result.stderr:
        raise DevtoolError(f"could not remove builder {cid}: {result.stderr.strip()}")


def _attach_builder(cid, options, cancelled):
    client = None
    status = None
    try:
        if not cancelled():
            client = subprocess.Popen(["docker", "start", "--attach", cid], **options)
            while not cancelled():
                try:
                    status = client.wait(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    continue
        return status
    finally:
        # --rm handles success. A failed or interrupted start can leave
        # a container behind even if the Docker client exited.
        try:
            if status != 0:
                _remove_builder(cid, options)
        finally:
            if client is not None and status is None:
                try:
                    client.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    client.kill()
                    client.wait()


def _run_builder(argv, source):
    # Keep the Docker clients out of the terminal's process group. Record a
    # cancellation during create, so we always have an ID before acting on it.
    cancelled = None

    def cancel(signum, frame):
        nonlocal cancelled
        cancelled = cancelled or signum

    options = dict(cwd=source, env=external_environment(), start_new_session=True)
    previous = {sig: signal.signal(sig, cancel) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        created = subprocess.run(argv, stdout=subprocess.PIPE, text=True, **options)
        status = created.returncode
        if status == 0:
            cid = created.stdout.strip()
            if not cid:
                raise DevtoolError("docker create returned no builder ID")
            status = _attach_builder(cid, options, lambda: cancelled)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    if cancelled == signal.SIGINT:
        raise KeyboardInterrupt
    return 128 + cancelled if cancelled else status


def execute(config, task, args, command, *, host=False):
    source = physical(config.root / task.source_dir)
    if not source.is_dir():
        raise DevtoolError(f"{task.name}: missing {source}, run source download {task.name}")
    build = physical(config.output / "build" / task.build_dir) if task.build_dir else source
    build.mkdir(parents=True, exist_ok=True)
    shell = ["/bin/bash", "-e", "-o", "pipefail", "-c", command]
    env = dict(config.data.get("env", {}))
    env.update(DEVTOOL_HOST_BUILD_DIR=str(build), DEVTOOL_CWD=os.getcwd(),
               BUILD_USER=getpass.getuser(), BUILD_HOST=socket.gethostname(),
               BUILD_JOBS=str(getattr(args, "jobs", None) or env.get("BUILD_JOBS", "1")))
    if task.builder_image and not host:
        env.update(SOURCE_DIR="/source", BUILD_DIR="/build" if task.build_dir else "/source")
        argv = ["docker", "create", "--rm", "--init", "--network=none", "--pull=never",
                "--user", f"{os.getuid()}:{os.getgid()}", "--workdir", "/source",
                "--volume", f"{source}:/source:" + ("ro" if task.build_dir else "rw")]
        if task.build_dir:
            argv.extend(["--volume", f"{build}:/build:rw"])
        for key, value in env.items():
            argv.extend(["--env", f"{key}={value}"])
        argv.extend(["--entrypoint", shell[0], task.builder_image, *shell[1:]])
        status = _run_builder(argv, source)
    else:
        env.update(SOURCE_DIR=str(source), BUILD_DIR=str(build), DEVTOOL_CONFIG=str(config.path),
                   DEVTOOL_OUTPUT_ROOT=str(physical(config.output)),
                   DEVTOOL_TARGET_ROOT=str(physical(config.output / "target")),
                   DEVTOOL_IMAGE_ROOT=str(physical(config.output / "image")))
        status = run_host(shell, cwd=source, env=external_environment() | env)
    return status, build
