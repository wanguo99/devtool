"""Use real signals and a private terminal, never the test runner's group."""
import os
import pty
import signal
import subprocess
import sys
import time
from unittest.mock import patch

from devtool_core.cli import main
from devtool_core.model import DevtoolError
from .test_selection import Workspace


# The trailing ":" in the task keeps Bash as the immediate child. A second
# invocation cannot acquire this marker while the original writer is alive.
COMMAND = "python3 -B worker.py; :"
WORKER = """
import fcntl, os, signal, sys, time
from pathlib import Path

writer = open("writer", "a")
fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
if Path("retry").exists():
    sys.exit(0)

def cancel(number, frame):
    fd = os.open(os.environ["DEVTOOL_OUTPUT_ROOT"], os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        Path("received").write_text(str(number))
    finally:
        os.close(fd)

signal.signal(signal.SIGINT, cancel)
signal.signal(signal.SIGTERM, cancel)

def resumed(*args):
    assert os.tcgetpgrp(0) == os.getpgrp()
    Path("continued").touch()

signal.signal(signal.SIGCONT, resumed)
if os.isatty(0):
    assert os.tcgetpgrp(0) == os.getpgrp()
    if input() != "hello":
        sys.exit(1)
Path("ready").touch()
end = time.monotonic() + 8
while not Path("stop").exists() and time.monotonic() < end:
    time.sleep(0.02)
"""


class HostInterrupt(Workspace):
    def setUp(self):
        super().setUp()
        (self.root / "worker.py").write_text(WORKER)
        self.task = """include = "build-baseline.toml"
[tasks.job]
source_dir = "."
build_dir = "job"
artifacts = [{from="out", to="target/out"}]
"""
        self.build.write_text(self.task + """build = 'echo previous > "$BUILD_DIR/out"'\n""")
        self.cli("build", "job", "-b", "demo")

    def configure(self, phase, command=COMMAND):
        self.action = "build" if phase == "post_build" else phase
        self.args = ["--project", str(self.root), self.action, "job", "-b", "demo"]
        self.command = [sys.executable, "-m", "devtool_core", *self.args]
        # A failed post_build must not publish the replacement file.
        build = "" if phase == "build" else """build = 'echo replaced > "$BUILD_DIR/out"'\n"""
        self.build.write_text(self.task + build + f"{phase} = '{command}'\n")

    def wait_for(self, name):
        deadline = time.monotonic() + 4
        while not (self.root / name).exists():
            self.assertLess(time.monotonic(), deadline, name)
            time.sleep(0.02)

    def retry(self, sig):
        received = self.root / "received"
        self.assertTrue(received.exists(), "no signal under the output lock")
        self.assertEqual(received.read_text(), str(int(sig)))
        self.assertEqual((self.project / "target/out").read_text(), "previous\n")
        (self.root / "retry").touch()
        self.cli(self.action, "job", "-b", "demo")

    def interrupt(self, phase, sig, send=os.kill):
        prefix = 'trap "" TERM; ' if sig == signal.SIGTERM else ""
        self.configure(phase, prefix + COMMAND)
        cli = subprocess.Popen(self.command, start_new_session=True, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.wait_for("ready")
            self.assertIn("output busy", self.cli(self.action, "job", "-b", "demo", code=2))
            send(cli.pid, sig)
            self.assertEqual(cli.wait(timeout=4), 128 + sig)
            self.retry(sig)
        finally:
            (self.root / "stop").touch()
            if cli.poll() is None:
                cli.kill()
                cli.wait(timeout=2)

    def test_entry_int(self):
        self.interrupt("build", signal.SIGINT)

    def test_entry_term(self):
        self.interrupt("build", signal.SIGTERM)

    def test_group_int(self):
        self.interrupt("build", signal.SIGINT, os.killpg)

    def test_post_build(self):
        self.interrupt("post_build", signal.SIGINT)

    def test_clean(self):
        self.interrupt("clean", signal.SIGTERM)

    def test_distclean(self):
        self.interrupt("distclean", signal.SIGINT, os.killpg)

    def foreground(self, suspend=False):
        self.configure("build")
        pid, master = pty.fork()
        if not pid:
            try:
                if suspend:
                    status = main(self.args)
                else:
                    # Stay in the caller's group as an unrelated bystander.
                    signal.signal(signal.SIGINT, lambda *_: (self.root / "spill").touch())
                    status = subprocess.call(self.command, timeout=6)
                if os.tcgetpgrp(0) == os.getpgrp():
                    (self.root / "restored").write_text(str(status))
                    self.wait_for("stop")
            finally:
                os._exit(0)
        try:
            os.write(master, b"hello\n")
            self.wait_for("ready")
            if suspend:
                os.write(master, b"\x1a")
                deadline = time.monotonic() + 3
                while not os.waitid(os.P_PID, pid, os.WSTOPPED | os.WNOHANG | os.WNOWAIT):
                    self.assertLess(time.monotonic(), deadline, "controller did not suspend")
                    time.sleep(0.02)
                self.assertEqual(os.tcgetpgrp(master), pid)
                os.kill(pid, signal.SIGCONT)
                self.wait_for("continued")
            os.write(master, b"\x03")
            self.wait_for("restored")
            self.assertEqual((self.root / "restored").read_text(), "130")
            self.assertFalse((self.root / "spill").exists())
            self.retry(signal.SIGINT)
        finally:
            (self.root / "stop").touch()
            os.close(master)
            if not os.waitpid(pid, os.WNOHANG)[0]:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)

    def test_foreground_input_and_ctrl_c(self):
        self.foreground()

    def test_foreground_suspend_resume(self):
        self.foreground(suspend=True)

    def test_piped_input_and_nonzero_exit(self):
        hook = self.root / "hook"
        hook.write_text('echo loaded >> "$BASH_ENV.log"\n')
        command = 'read -r line; echo "$line:$SAMPLE"; exit 17'
        self.configure("build", command)
        result = subprocess.run(self.command, env=os.environ | {"BASH_ENV": str(hook), "SAMPLE": "env"},
                                text=True, input="stdin value\n", capture_output=True, timeout=4)
        self.assertEqual(result.returncode, 17, result.stderr)
        self.assertIn("stdin value:env", result.stdout)
        self.assertEqual((self.root / "hook.log").read_text(), "loaded\n")

    def test_frozen_suspension_rejects_another_executable(self):
        from devtool_core.execution.host import _suspend

        with (patch.object(sys, "frozen", True, create=True),
              patch.object(os, "getppid", return_value=42),
              patch.object(os, "getpgrp", return_value=42),
              patch.object(os, "getpgid", return_value=42),
              patch.object(os, "getsid", return_value=41),
              patch.object(os, "pidfd_open", return_value=os.open(os.devnull, os.O_RDONLY), create=True),
              patch.object(os.path, "samefile", return_value=False),
              patch.object(signal, "pidfd_send_signal", create=True) as send,
              patch.object(os, "kill") as kill):
            with self.assertRaisesRegex(DevtoolError, "cannot verify"):
                _suspend()
            send.assert_not_called()
            kill.assert_not_called()
