"""Controller-only interactive SSH session, reusable by cooperating transports.

OpenSSH reads the password directly from the controlling terminal.  Only a
private Unix control socket and its exact destination are inherited by tasks;
the optional --passwd value stays in this controller process and is not
forwarded in an argv, stored in state, or logged.
"""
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


def read_password_file(path):
    """Read one private password line without following a symlink or FIFO."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o002:
                raise DevtoolError("Password file must be a regular file owned by the current user and not writable by everyone")
            data = stream.read(4097)
    except OSError as exc:
        raise DevtoolError("Cannot read private password file") from exc
    if len(data) > 4096:
        raise DevtoolError("Password file exceeds the allowed size")
    try:
        value = data.decode("utf-8")
    except UnicodeError as exc:
        raise DevtoolError("Password file must contain a UTF-8 password") from exc
    return value.removesuffix("\n").removesuffix("\r")


def command_options(argv):
    """Consume local auth options before forwarding or recording any command."""
    clean, selected = [], {}
    i = 0
    while i < len(argv):
        word = argv[i]
        if word == "--":
            clean.extend(argv[i:]); break
        flag = word.split("=", 1)[0]
        if flag not in ("--ssh-auth", "--passwd", "--passwd-file"):
            clean.append(word); i += 1; continue
        if flag in selected:
            raise DevtoolError("Duplicate SSH authentication option")
        if "=" in word:
            value = word.split("=", 1)[1]; i += 1
        else:
            if i + 1 >= len(argv):
                raise DevtoolError("Missing SSH authentication option value")
            value = argv[i + 1]; i += 2
        selected[flag] = value
    if not selected:
        return clean, None, False, None
    if "--passwd" in selected and "--passwd-file" in selected:
        raise DevtoolError("Use either --passwd or --passwd-file, not both")
    password = selected.get("--passwd")
    if "--passwd-file" in selected:
        password = read_password_file(selected["--passwd-file"])
    mode = selected.get("--ssh-auth", "password" if password is not None else "key")
    if mode not in ("key", "password"):
        raise DevtoolError("--ssh-auth accepts only key or password (not a password value)")
    if password is not None and (mode != "password" or not password or any(c in password for c in "\0\r\n")):
        raise DevtoolError("Invalid password value or incompatible key authentication")
    if mode == "key":
        return clean, None, True, None
    limit = clean.index("--") if "--" in clean else len(clean)
    hosts = []
    for i, arg in enumerate(clean[:limit]):
        if arg == "--host":
            hosts.append(clean[i + 1] if i + 1 < limit else "")
        elif arg.startswith("--host="):
            hosts.append(arg.split("=", 1)[1])
    if len(hosts) > 1:
        raise DevtoolError("Password SSH accepts only one explicit --host")
    return clean, valid_host(hosts[0]) if hosts else "", True, password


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
def password_session(host, password=None, *, port=22, known_hosts=None):
    """Keep one OpenSSH master alive, interactive or one-shot local askpass."""
    valid_host(host)
    if not 1 <= port <= 65535:
        raise DevtoolError("Invalid SSH session port")
    if any(k in os.environ for k in (HOST_ENV, SOCKET_ENV, PORT_ENV)):
        raise DevtoolError("Nested SSH password sessions are not supported")
    with ExitStack() as resources:
        if password is None:
            try:
                fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
            except OSError as exc:
                raise DevtoolError("Password SSH needs a controlling terminal; use --passwd-file or key authentication for unattended execution") from exc
            tty = resources.enter_context(os.fdopen(fd, "rb+", buffering=0))
            if not os.isatty(tty.fileno()) or os.tcgetpgrp(tty.fileno()) != os.getpgrp():
                raise DevtoolError("Password SSH requires the foreground terminal")
        else:
            if not password or any(c in password for c in "\0\r\n"):
                raise DevtoolError("Invalid SSH password")
            tty = None
        directory = Path(resources.enter_context(tempfile.TemporaryDirectory(prefix="devtool-ssh-", dir="/tmp")))
        socket = str(directory / "control")
        env = external_environment()
        for key in ("SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "DEVTOOL_ASKPASS_SOCKET"):
            env.pop(key, None)
        listener = None
        if password is not None:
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
                   "-o", "StrictHostKeyChecking=" + ("ask" if tty and not known_hosts else "yes"),
                   "-o", "ConnectTimeout=10", "-o", "NumberOfPasswordPrompts=1",
                   "-o", "PreferredAuthentications=" + ("password,keyboard-interactive" if tty else "password"),
                   "-o", "PubkeyAuthentication=no", "-o", "ClearAllForwardings=yes",
                   "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-p", str(port), "--", host]
        master = subprocess.Popen(command, stdin=tty if tty else subprocess.DEVNULL,
                                  stdout=tty, stderr=tty, env=env,
                                  start_new_session=tty is None)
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


def endpoint(plan, explicit_host):
    """Resolve exactly one password destination from a reviewed native plan."""
    targets = set(plan.ssh_targets)
    if targets:
        if len(targets) != 1:
            raise DevtoolError("One password session may only address one SSH endpoint; execute targets separately")
        host, port = next(iter(targets))
        if explicit_host and explicit_host != host:
            raise DevtoolError("Password session destination differs from the planned target")
        return valid_host(host), port
    if explicit_host:
        return valid_host(explicit_host), 22
    raise DevtoolError("Password SSH requires a resolved SSH target or an explicit --host")


def native_argv(argv, environment):
    """Add session options at execution only, leaving the recorded plan intact."""
    if not any(k in environment for k in (HOST_ENV, SOCKET_ENV, PORT_ENV)):
        return argv
    if not argv or argv[0] != "ssh" or "--" not in argv or "-p" not in argv:
        raise DevtoolError("Invalid native SSH execution plan")
    sep = argv.index("--")
    if sep + 1 >= len(argv):
        raise DevtoolError("Invalid native SSH destination")
    return (*argv[:sep], *session_options(argv[sep+1], port=int(argv[argv.index("-p")+1]), environment=environment), *argv[sep:])
