"""One OpenSSH password session shared by SSH commands and rsync."""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import re
import stat
import socket as unix_socket
import subprocess
import tempfile
import time

from ..model import DevtoolError
from . import external_environment

HOST = re.compile(r"[A-Za-z0-9_.-]+@[A-Za-z0-9][A-Za-z0-9.-]*\Z")
HOST_ENV = "DEVTOOL_SSH_SESSION_HOST"
SOCKET_ENV = "DEVTOOL_SSH_SESSION_SOCKET"
PORT_ENV = "DEVTOOL_SSH_SESSION_PORT"


def valid_host(host):
    if not HOST.fullmatch(host or "") or host.startswith("-"):
        raise DevtoolError("Password SSH requires an explicit user@host")
    return host


def private_socket(path):
    p = Path(path)
    if (not p.is_absolute() or p.resolve() != p or p.name != "control"
            or p.parent.parent != Path("/tmp") or not p.parent.name.startswith("devtool-ssh-")):
        raise DevtoolError("Invalid private SSH session socket")
    try:
        directory = p.parent.stat()
        info = p.lstat()
    except OSError as exc:
        raise DevtoolError("SSH password session is no longer available") from exc
    if (directory.st_uid != os.getuid() or not stat.S_ISDIR(directory.st_mode)
            or stat.S_IMODE(directory.st_mode) != 0o700
            or info.st_uid != os.getuid() or not stat.S_ISSOCK(info.st_mode)):
        raise DevtoolError("SSH session socket must belong to this controller user")
    return str(p)


def session_options(host, *, port=22, environment=None):
    """Local SSH/rsync argv suffix; refuse mismatched or expired sessions.

    A dead multiplex connection must fail rather than silently authenticating
    another connection. ProxyCommand=false is only used on mux clients.
    """
    env = os.environ if environment is None else environment
    bound, socket, bound_port = env.get(HOST_ENV), env.get(SOCKET_ENV), env.get(PORT_ENV)
    if bound is None and socket is None and bound_port is None:
        return []
    if bound != valid_host(host) or not socket or bound_port != str(port):
        raise DevtoolError("SSH password session does not match the requested target")
    return ["-S", private_socket(socket), "-o", "ControlMaster=no", "-o", "ProxyCommand=false"]


# This static helper contains no credentials. OpenSSH captures its stdout in
# its own askpass pipe; the one-shot local Unix socket holds no disk data.
ASKPASS = '#!/usr/bin/env python3\nimport os, socket, sys\nif os.environ.get("SSH_ASKPASS_PROMPT") == "confirm":\n    raise SystemExit(1)\nwith socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:\n    client.connect(os.environ["DEVTOOL_ASKPASS_SOCKET"])\n    with client.makefile("rb") as stream:\n        sys.stdout.buffer.write(stream.read())\n'


@contextmanager
def device_known_hosts(host, port, key):
    """Bind a validated host key to exactly one destination for this invocation."""
    if key is None:
        yield None
        return
    name = valid_host(host).split("@")[1]
    if port != 22:
        name = f"[{name}]:{port}"
    with tempfile.TemporaryDirectory(prefix="devtool-host-", dir="/tmp") as directory:
        path = Path(directory) / "known_hosts"
        path.write_text(f"{name} {key}\n", encoding="ascii")
        yield str(path)


def host_key_options(known_hosts):
    if not known_hosts:
        return []
    return ["-o", "UserKnownHostsFile=" + known_hosts, "-o", "GlobalKnownHostsFile=none",
            "-o", "UpdateHostKeys=no", "-o", "VerifyHostKeyDNS=no", "-o", "HostKeyAlgorithms=ssh-ed25519"]


@contextmanager
def password_session(host, password, *, port=22, known_hosts=None):
    """Keep one OpenSSH master alive using a one-shot local askpass socket."""
    valid_host(host)
    if not 1 <= port <= 65535:
        raise DevtoolError("Invalid SSH session port")
    if any(k in os.environ for k in (HOST_ENV, SOCKET_ENV, PORT_ENV)):
        raise DevtoolError("Nested SSH password sessions are not supported")
    with ExitStack() as resources:
        if not isinstance(password, str) or not password or any(c in password for c in "\0\r\n"):
            raise DevtoolError("Invalid SSH password")
        directory = Path(resources.enter_context(tempfile.TemporaryDirectory(prefix="devtool-ssh-", dir="/tmp")))
        socket = str(directory / "control")
        env = external_environment()
        for key in ("SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "DEVTOOL_ASKPASS_SOCKET"):
            env.pop(key, None)
        # Non-interactive mode must never accept a new/unverified host
        # key or send a password to a keyboard-interactive challenge.
        helper = directory / "askpass"
        helper.write_text(ASKPASS)
        helper.chmod(0o700)
        secret_socket = directory / "askpass.sock"
        listener = resources.enter_context(unix_socket.socket(unix_socket.AF_UNIX, unix_socket.SOCK_STREAM))
        listener.bind(str(secret_socket)); secret_socket.chmod(0o600)
        listener.listen(1); listener.setblocking(False)
        env.update(SSH_ASKPASS=str(helper), SSH_ASKPASS_REQUIRE="force",
                   DEVTOOL_ASKPASS_SOCKET=str(secret_socket), DISPLAY="devtool")
        command = ["ssh", "-F", "/dev/null", "-N", "-S", socket,
                   "-o", "ControlMaster=yes", "-o", "ControlPersist=no",
                   *host_key_options(known_hosts), "-o", "BatchMode=no",
                   "-o", "StrictHostKeyChecking=yes",
                   "-o", "ConnectTimeout=10", "-o", "NumberOfPasswordPrompts=1",
                   "-o", "PreferredAuthentications=password",
                   "-o", "PubkeyAuthentication=no", "-o", "ClearAllForwardings=yes",
                   "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-p", str(port), "--", host]
        master = subprocess.Popen(command, stdin=subprocess.DEVNULL, env=env, start_new_session=True)
        try:
            deadline = time.monotonic() + 180
            while not Path(socket).exists():
                if master.poll() is not None:
                    raise DevtoolError("SSH password authentication did not establish a session")
                if time.monotonic() >= deadline:
                    raise DevtoolError("SSH password authentication timed out")
                if listener is not None:
                    try:
                        connection, _ = listener.accept()
                    except BlockingIOError:
                        pass
                    else:
                        with connection:
                            connection.settimeout(2)
                            connection.sendall(password.encode() + b"\n")
                        password = None
                        listener.close(); listener = None
                time.sleep(0.1)
            private_socket(socket)
            if master.poll() is not None:
                raise DevtoolError("SSH password session exited")
            if listener is not None:
                listener.close()
            os.environ[HOST_ENV] = host
            os.environ[SOCKET_ENV] = socket
            os.environ[PORT_ENV] = str(port)
            yield
        finally:
            os.environ.pop(HOST_ENV, None)
            os.environ.pop(SOCKET_ENV, None)
            os.environ.pop(PORT_ENV, None)
            if master.poll() is None:
                master.terminate()
                try:
                    master.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    master.kill()
                    master.wait()
