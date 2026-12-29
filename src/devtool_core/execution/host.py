"""Supervise the host task's own process group while the project is locked."""
from contextlib import ExitStack, contextmanager, suppress
import os
import signal
from subprocess import DEVNULL, PIPE, Popen, TimeoutExpired
import sys
import time

from ..model import DevtoolError
from ..runtime import external_environment


def _transfer(tty, owner, target):
    # Reclaiming the terminal runs in the background. Never take it from
    # another foreground job.
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTTOU})
    try:
        if os.tcgetpgrp(tty) == owner:
            os.tcsetpgrp(tty, target)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def _reap(process):
    try:
        process.wait(timeout=0.5)
    except TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=1)
        except TimeoutExpired:
            raise DevtoolError("timed out stopping host task") from None


@contextmanager
def _foreground():
    try:
        tty = os.open("/dev/tty", os.O_RDONLY | os.O_NOCTTY)
    except OSError:
        # Without a controlling terminal, Bash can lead the task group itself.
        yield 0, None
        return

    # Put the group in the foreground before any task can read the terminal.
    # A private reader also reports Ctrl+C if the task ignores it. Do not run
    # the project's shell startup hooks or apply TMOUT to this reader.
    with ExitStack() as cleanup:
        cleanup.callback(os.close, tty)
        leader = Popen(["/bin/bash", "-p", "-c", "unset TMOUT; read -r"],
                       env=external_environment(), process_group=0,
                       stdin=PIPE, stdout=DEVNULL, stderr=DEVNULL)
        cleanup.callback(_reap, leader)
        cleanup.callback(leader.stdin.close)
        _transfer(tty, os.getpgrp(), leader.pid)
        cleanup.callback(_transfer, tty, leader.pid, os.getpgrp())
        yield leader.pid, tty


def _suspend():
    if not getattr(sys, "frozen", False):
        os.kill(os.getpid(), signal.SIGSTOP)
        return

    # The one-file bootloader is the shell's job leader. Pin its identity
    # before checking the parent, session, group and executable. Never stop
    # the caller's whole group or an unverified wrapper.
    parent = os.getppid()
    error = "cannot verify the executable launcher for terminal suspension"
    if (parent <= 1 or parent != os.getpgrp() or not hasattr(os, "pidfd_open")
            or not hasattr(signal, "pidfd_send_signal")):
        raise DevtoolError(error)
    handle = os.pidfd_open(parent)
    try:
        if (os.getpgid(parent) != parent or os.getsid(parent) != os.getsid(0)
                or not os.path.samefile("/proc/self/exe", f"/proc/{parent}/exe")
                or os.getppid() != parent):
            raise DevtoolError(error)
        # Block before stopping the launcher so an immediate fg is not lost.
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGCONT})
        try:
            signal.pidfd_send_signal(handle, signal.SIGSTOP)
            while signal.sigtimedwait({signal.SIGCONT}, 0.2) is None:
                if os.getppid() != parent:
                    raise DevtoolError("executable launcher exited while suspended")
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
    finally:
        os.close(handle)


def _terminal_signal(group, tty):
    # Ctrl+C reaches the foreground group directly. WNOWAIT keeps the
    # leader's PID reserved until the last signal to this group.
    event = os.waitid(os.P_PID, group, os.WEXITED | os.WSTOPPED | os.WNOHANG | os.WNOWAIT)
    if not event:
        return None
    if event.si_code == os.CLD_KILLED and event.si_status in (signal.SIGINT, signal.SIGTERM):
        return event.si_status
    if event.si_code == os.CLD_STOPPED:
        # Let the invoking shell observe Ctrl+Z and resume us with fg.
        _transfer(tty, group, os.getpgrp())
        _suspend()
        _transfer(tty, os.getpgrp(), group)
        os.killpg(group, signal.SIGCONT)
        return None
    raise DevtoolError("host task group leader exited unexpectedly")


def _stop_group(group, sig, *, delivered):
    # The shell can exit before its children. Keep the output locked through
    # the grace period even if the shell has already exited.
    with suppress(ProcessLookupError):
        if not delivered:
            os.killpg(group, sig)
        time.sleep(0.4)
        os.killpg(group, signal.SIGKILL)


def run_host(argv, *, cwd, env):
    cancelled = None

    def cancel(signum, frame):
        nonlocal cancelled
        cancelled = cancelled or signum

    # Defer cancellation through startup and cleanup. Restore the caller's
    # handlers only after reaping the task and returning its terminal.
    with ExitStack() as cleanup:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous = signal.signal(sig, cancel)
            cleanup.callback(signal.signal, sig, previous)

        group, tty = cleanup.enter_context(_foreground())
        if not cancelled:
            task = Popen(argv, cwd=cwd, env=env, process_group=group)
            cleanup.callback(_reap, task)
            done = delivered = None
            delay = 0.001
            try:
                while not cancelled:
                    # WNOWAIT reserves the group ID until the last possible
                    # signal, including when the task itself is the leader.
                    done = os.waitid(os.P_PID, task.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                    if group:
                        delivered = _terminal_signal(group, tty)
                        if delivered:
                            cancel(delivered, None)
                    if done or cancelled:
                        break
                    time.sleep(delay)
                    delay = min(0.05, delay * 2)
            finally:
                if cancelled or not done:
                    _stop_group(group or task.pid, cancelled or signal.SIGTERM, delivered=delivered)

    if cancelled == signal.SIGINT:
        raise KeyboardInterrupt
    return 128 + cancelled if cancelled else task.returncode
