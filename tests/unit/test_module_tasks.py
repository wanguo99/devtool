import os
import signal
import subprocess
from unittest.mock import patch
from .test_selection import Workspace


class Tasks(Workspace):
    def setUp(self):
        super().setUp()
        self.build.write_text("""include = "build-baseline.toml"
[env]
BUILD_PROFILE = "release"
[tasks.all]
dependencies = ["first", "second", "image"]
[tasks.base]
source_dir = "."
build = 'test "$SOURCE_DIR" = "$BUILD_DIR" && echo "$BUILD_PROFILE $BUILD_JOBS" >> log'
clean = 'echo clean-base >> log'
[tasks.first]
source_dir = "."
dependencies = ["base"]
build_dir = "with space"
build = '''
msg="first"
echo "$msg" | tee "$BUILD_DIR/msg" >> log
'''
clean = 'echo clean-first >> log'
artifacts = [{from="msg", to="target/file"}]
[tasks.second]
source_dir = "."
dependencies = ["base"]
build = 'cat "$DEVTOOL_TARGET_ROOT/file" >> log'
[tasks.image]
source_dir = "."
build = 'echo image >> log'
""")
        self.cli("config", "set", "--build-profile", "demo")

    def test_sequence(self):
        for flag in ("--debug", "--release"):
            self.cli("build", flag, code=2)
        output = self.cli("build", "--jobs", "3")
        self.assertEqual(output.splitlines(), [
            f"======== build-{name} ========" for name in ("base", "first", "second", "image")
        ])
        self.cli("build", "image")
        self.assertEqual(self.cli("clean", "first").strip(), "======== clean-first ========")
        self.cli("clean")
        self.assertEqual((self.root / "log").read_text().splitlines(),
                         ["release 3", "first", "first", "image", "image", "clean-first", "clean-first", "clean-base"])

    def test_local_task_sees_invocation_directory(self):
        self.build.write_text(self.build.read_text().replace('echo image', 'echo "$DEVTOOL_CWD"'))
        self.cli("build", "image")
        self.assertEqual((self.root / "log").read_text().strip(), os.getcwd())

    def test_job_default_and_override(self):
        self.build.with_name("build-baseline.toml").write_text('[env]\nBUILD_JOBS="7"\n')
        self.cli("build", "base")
        self.cli("build", "base", "--jobs", "1")
        self.assertEqual((self.root / "log").read_text().splitlines(), ["release 7", "release 1"])

    def test_failures(self):
        original = self.build.read_text()
        for replacement in ('["bad"]', '["first"]'):
            self.build.write_text(original.replace('["base"]', replacement))
            self.cli("build", code=2)
        self.build.write_text(original.replace('msg="first"', 'exit 17 | cat'))
        self.assertIn("first: exit 17", self.cli("build", code=17))
        self.assertFalse((self.project / "target").exists())
        self.assertEqual((self.root / "log").read_text(), "release 1\n")

    @patch("devtool_core.execution.component_build.subprocess.run")
    @patch("devtool_core.execution.component_build.subprocess.Popen")
    def test_builder(self, popen, run):
        self.build.write_text(self.build.read_text().replace('build_dir =', 'builder_image = "sample"\nbuild_dir ='))
        self.build.with_name("build-baseline.toml").write_text('[env]\nBUILD_JOBS="7"\n')
        run.return_value.returncode = 0
        run.return_value.stdout = "a" * 64 + "\n"
        popen.return_value.wait.return_value = 7
        self.assertIn("first: exit 7", self.cli("build", code=7))
        create = next(call.args[0] for call in run.call_args_list if call.args[0][:2] == ["docker", "create"])
        self.assertIn("BUILD_JOBS=7", create)
        popen.return_value.wait.return_value = 0
        self.cli("build", "--jobs", "2", code=2)
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], ["docker", "create"])
        self.assertEqual(popen.call_args.args[0], ["docker", "start", "--attach", "a" * 64])
        for item in ["--rm", "--init", "--network=none", "--pull=never", "BUILD_DIR=/build", "SOURCE_DIR=/source",
                     "BUILD_JOBS=2", "DEVTOOL_CWD=" + os.getcwd(),
                     "DEVTOOL_HOST_BUILD_DIR=" + str(self.project / "build/with space"),
                     str(self.root) + ":/source:ro", str(self.project / "build/with space") + ":/build:rw"]:
            self.assertIn(item, argv)

    @patch("devtool_core.execution.component_build.subprocess.run")
    @patch("devtool_core.execution.component_build.subprocess.Popen")
    def test_cancel_builder(self, popen, run):
        self.build.write_text(self.build.read_text().replace('build_dir =', 'builder_image = "sample"\nbuild_dir ='))
        cid = "b" * 64
        original = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}

        def create(argv, **kwargs):
            if argv[:2] == ["docker", "create"]:
                self.assertTrue(kwargs["start_new_session"])
                if during_create:
                    signal.raise_signal(sig)
                return subprocess.CompletedProcess(argv, 0, cid + "\n")
            return subprocess.CompletedProcess(argv, 0)

        def interrupt(timeout):
            popen.return_value.wait.side_effect = None
            popen.return_value.wait.return_value = 137
            signal.raise_signal(sig)
            raise subprocess.TimeoutExpired("docker", timeout)

        run.side_effect = create
        for during_create, sig, code in [(True, signal.SIGTERM, 143), (False, signal.SIGINT, 130)]:
            with self.subTest(sig=sig):
                popen.return_value.wait.side_effect = [0] if during_create else interrupt
                output = self.cli("build", code=code)
                self.assertEqual(run.call_args.args[0], ["docker", "rm", "--force", cid])
                if during_create:
                    popen.assert_not_called()
                else:
                    self.assertTrue(popen.call_args.kwargs["start_new_session"])
                    self.assertIn("cancelled", output)
                self.assertFalse((self.project / "target").exists())
                for number, handler in original.items():
                    self.assertEqual(signal.getsignal(number), handler)
