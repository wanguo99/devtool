"""Bounded logging and owned subprocess-group execution."""
from __future__ import annotations

import os
import selectors
import shutil
import signal
import subprocess
import sys
import time
import threading
from contextlib import contextmanager

from ..model import Step, DevtoolError
from ..runtime import external_environment, frozen
from .preflight import command_path
from .secrets import Redactor, resolve_environment

LOG_LIMIT = 8 * 1024 * 1024
LINE_LIMIT = 64 * 1024


class StepInterrupted(DevtoolError):
    def __init__(self, message, details, exit_code, truncated):
        super().__init__(message)
        self.details = details
        self.exit_code = exit_code
        self.truncated = truncated


@contextmanager
def interruption_requests():
    """Defer signal handling to the process loop, not arbitrary log/state writes."""
    requests = []
    handlers = {}
    last_request = None
    # A one-file bootloader and its Python worker share the terminal group.
    # A single group signal can reach the worker directly and again through
    # the bootloader's forwarding. Coalesce only that near-simultaneous
    # duplicate, while retaining direct PID signalling.
    coalesce = frozen()

    def request(signum, frame):
        nonlocal last_request
        timestamp = time.monotonic()
        if coalesce and last_request is not None:
            previous, arrived = last_request
            if previous == signum and timestamp - arrived < 0.15:
                return
        last_request = (signum, timestamp)
        requests.append(signum)

    if threading.current_thread() is threading.main_thread():
        try:
            for sig in (signal.SIGINT, signal.SIGTERM):
                handlers[sig] = signal.signal(sig, request)
            yield requests
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
    else:
        yield requests


class BoundedOutput:
    def __init__(self, stream, redactor: Redactor, limit=LOG_LIMIT, console=None, observer=None):
        self.stream = stream
        self.redactor = redactor
        self.limit = limit
        self.console = sys.stdout if console is None else console
        self.written = 0
        self.truncated = False
        self.pending = bytearray()
        self.discard_line = False
        self.observer = observer

    def line(self, value: str):
        if self.observer is not None:
            self.observer(value)
        safe = self.redactor.text(value)
        print(safe, end="", file=self.console, flush=True)
        raw = safe.encode("utf-8", errors="replace")
        remaining = self.limit - self.written
        if remaining > 0 and raw:
            # A truncated UTF-8 tail must remain a valid text log.
            data = raw[:remaining].decode("utf-8", errors="ignore")
            self.stream.write(data)
            self.written += len(data.encode())
            self.stream.flush()
        if len(raw) > remaining and not self.truncated:
            self.truncated = True
            print("[devtool] log limit reached; remaining output is not persisted", file=sys.stderr, flush=True)

    def feed(self, raw: bytes):
        # Whole bounded lines are redacted before any bytes are exposed. An
        # overlong line is suppressed rather than leaking a split secret.
        for i, piece in enumerate(raw.split(b"\n")):
            if i:
                if self.discard_line:
                    self.line("[devtool] overlong output line omitted\n")
                else:
                    self.line(self.pending.decode("utf-8", errors="replace") + "\n")
                self.pending.clear()
                self.discard_line = False
            if not self.discard_line:
                if len(self.pending) + len(piece) > LINE_LIMIT:
                    self.pending.clear()
                    self.discard_line = True
                else:
                    self.pending.extend(piece)

    def finish(self):
        if self.discard_line:
            self.line("[devtool] overlong output line omitted\n")
        elif self.pending:
            self.line(self.pending.decode("utf-8", errors="replace") + "\n")
        self.pending.clear()


def signal_group(process, sig):
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        pass


def group_alive(process):
    try:
        os.killpg(process.pid, 0)
        return True
    except ProcessLookupError:
        return False


def stop_process(process, grace):
    # Exceptional executor failures still stop the owned process group.
    signal_group(process, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        process.poll()
        if not group_alive(process):
            break
        time.sleep(0.05)
    signal_group(process, signal.SIGKILL)
    process.wait()


def run_step(step: Step, stream, redactor, log_limit, console=None, observer=None, progress=None):
    env = resolve_environment(step)
    if not step.cwd.is_dir():
        raise DevtoolError(f"working directory does not exist: {step.cwd}")
    if not command_path(step, env):
        raise DevtoolError(f"command not available: {step.argv[0]}")
    missing_tools = [tool for tool in step.tools if not shutil.which(tool)]
    if missing_tools:
        raise DevtoolError("missing transport tools: " + ", ".join(missing_tools))
    output = BoundedOutput(stream, redactor, log_limit, console, observer)
    argv = step.argv
    if step.target_kind == "ssh":
        from ..runtime.ssh_session import native_argv
        argv = native_argv(argv, env)
    with interruption_requests() as requests:
        process = subprocess.Popen(argv, cwd=step.cwd, env=external_environment(env, executable=step.argv[0]),
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        started = time.monotonic()
        settled = None
        reason = None
        terminating = None
        forced = False
        seen = 0
        details = {"policy": step.interrupt_policy, "termination_grace_seconds": step.termination_grace_seconds}

        def announce(status, message):
            print("[devtool] " + message, file=sys.stderr, flush=True)
            if progress is not None:
                progress(status, dict(details))

        def terminate(message):
            nonlocal terminating
            terminating = time.monotonic()
            signal_group(process, signal.SIGTERM)
            announce("TERMINATING", message)

        def force():
            nonlocal forced
            forced = True
            details["forced"] = True
            signal_group(process, signal.SIGKILL)
            announce("TERMINATING", "forcing termination of the current process group")

        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    now = time.monotonic()
                    code = process.poll()
                    if len(requests) > seen:
                        if reason is None:
                            reason = "interrupt"
                            details.update(reason=reason, signal=signal.Signals(requests[0]).name)
                            if step.interrupt_policy == "drain":
                                announce("DRAINING", "waiting for the current command; interrupt again to force termination")
                            else:
                                terminate("interrupt requested; allowing the current command to terminate")
                            seen = 1
                        if len(requests) > seen:
                            if not forced:
                                force()
                            seen = len(requests)
                    if (not forced and terminating is None and code is None and step.timeout is not None
                            and now - started >= step.timeout):
                        reason = "timeout"
                        details.update(reason=reason, timeout_seconds=step.timeout)
                        terminate(f"step timed out after {step.timeout} seconds; allowing termination grace")
                    if terminating is not None and not forced and now - terminating >= step.termination_grace_seconds:
                        if group_alive(process):
                            force()
                    # Keep reading the pipe throughout the grace/drain window.
                    # After TERM, wait for the whole owned group, not just its leader.
                    if code is not None and (terminating is None or forced or not group_alive(process)):
                        settled = settled or now
                        if not selector.get_map() or now - settled > 0.5:
                            break
                    for key, _ in selector.select(0.1):
                        chunk = os.read(key.fd, 8192)
                        if chunk:
                            output.feed(chunk)
                        else:
                            selector.unregister(key.fileobj)
                code = process.wait()
        except BaseException:
            stop_process(process, step.termination_grace_seconds)
            raise
        finally:
            output.finish()
            process.stdout.close()
        # A signal arriving during the final output flush still cancels the
        # remaining plan, even though this command has already returned.
        if reason is None and requests:
            reason = "interrupt"
            details.update(reason=reason, signal=signal.Signals(requests[0]).name)
        normalized = code if code >= 0 else 128 - code
        if reason is not None:
            known = (reason == "interrupt" and terminating is None and not forced and code >= 0
                     and not (step.target_kind != "local" and code == 255))
            details.update(process_exit_code=normalized, forced=forced,
                           outcome="known" if known else "unknown")
            result = 124 if reason == "timeout" else 128 + requests[0]
            message = (f"step timed out after {step.timeout} seconds" if reason == "timeout"
                       else "interrupted; no further commands scheduled")
            raise StepInterrupted(message, details, result, output.truncated)
        return normalized, output.truncated
