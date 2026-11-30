"""Single-table module orchestration; use the same native task/source engine."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.cli import main
from devtool_core.config import read_project
from devtool_core.model import DevtoolError
from devtool_core.planning.planner import make_plan


class ModuleTasks(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "project"
        self.root.mkdir()
        self.config = self.root / "devtool.toml"
        env = patch.dict(os.environ, {"DEVTOOL_STATE_HOME": str(self.base / "state"),
                                     "GIT_ALLOW_PROTOCOL": "file",
                                     "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")})
        env.start()
        self.addCleanup(env.stop)

    def call(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = main(["--project", str(self.root), *args])
        return code, out.getvalue(), err.getvalue()

    def load(self, config):
        self.config.write_text(config)
        return read_project(self.config)

    def cli_plan(self, *args):
        code, output, error = self.call("plan", *args)
        self.assertEqual(code, 0, error)
        return json.loads(output)

    def run_task(self, *args):
        code, output, error = self.call(*args)
        self.assertEqual(code, 0, output + error)

    def test_module_commands_groups_and_explicit_clean(self):
        config = '''
[defaults]
env = { COMMON = "global" }
[tasks.frontend]
source = {path="web", groups=["apps"]}
env = { MODE = "release" }
build_commands = [["echo","build-web"]]
clean_commands = [["echo","clean-web"]]
deploy_commands = [["echo","deploy-web"]]
[tasks.backend]
source = {path="server", groups=["apps"]}
build_commands = [["echo","build-server"]]
deploy_commands = [["echo","deploy-server"]]
[tasks.tools]
default = false
source = {path="tools", groups=["apps"]}
build_commands = [["echo","build-tools"]]
[tasks.frontend.deploy]
cwd = "."
env = { MODE = "deploy" }
[commands]
doctor = "echo ready"
'''
        project = self.load(config)
        self.assertEqual(project.tasks["build.frontend"].cwd, "web")
        self.assertEqual(project.tasks["deploy.frontend"].cwd, ".")
        self.assertEqual(project.tasks["deploy.frontend"].env, {"COMMON": "global", "MODE": "deploy"})
        self.assertEqual([s["task"] for s in self.cli_plan("build")["steps"]],
                         ["build.frontend", "build.backend"])
        self.assertEqual([s["task"] for s in self.cli_plan("build", "apps")["steps"]],
                         ["build.frontend", "build.backend", "build.tools"])
        single = self.cli_plan("build", "tools")
        self.assertEqual(single["steps"][0]["cwd"], str(self.root / "tools"))
        self.assertEqual(single["steps"][0]["argv"], ["echo", "build-tools"])
        deploy = self.cli_plan("deploy", "all")
        self.assertEqual(deploy["tasks"], ["deploy.frontend", "deploy.backend", "deploy.all"])
        self.assertEqual(self.cli_plan("clean")["steps"][0]["argv"], ["echo", "clean-web"])
        self.assertEqual(self.cli_plan("doctor")["steps"][0]["argv"], ["echo", "ready"])
        self.assertEqual(self.cli_plan("build", "frontend", "--", "with space")["steps"][0]["argv"][-1], "with space")
        self.assertNotEqual(self.call("plan", "build", "--", "--extra")[0], 0)
        self.assertFalse((self.base / "state").exists())
        self.assertFalse((self.root / "web").exists())
        self.assertEqual(self.call("validate")[0], 0)

    def test_user_style_task_table_defaults_to_source_name(self):
        self.load('''
[tasks.open5gs]
source = {url="ssh://git@example.invalid/team/open5gs.git", branch="main", groups=["core"]}
build_commands = [["python3","build.py"]]
clean_commands = [["python3","clean.py"]]
deploy_commands = [["python3","deploy.py"]]
''')
        self.assertEqual(self.cli_plan("download", "core")["tasks"],
                         ["source.clone.open5gs", "clone.core"])
        for operation in ("build", "clean", "deploy"):
            plan = self.cli_plan(operation, "core")
            self.assertEqual(plan["steps"][0]["task"], f"{operation}.open5gs")
            self.assertEqual(plan["steps"][0]["cwd"], str(self.root / "source/open5gs"))
            self.assertEqual(plan["steps"][0]["argv"], ["python3", f"{operation}.py"])

    def repo(self, name):
        path = self.base / name
        path.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
        (path / "input").write_text(name)
        subprocess.run(["git", "-C", str(path), "add", "input"], check=True)
        subprocess.run(["git", "-C", str(path), "-c", "user.name=Fixture",
                        "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
                        "commit", "-qm", "fixture"], check=True)
        return path

    def git(self, path, *args):
        return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()

    def test_real_download_update_build_clean_and_deploy(self):
        gnb, core, shared, optional = [self.repo(name) for name in ("gnb", "core", "shared", "optional")]
        build = [sys.executable, "-c", "from pathlib import Path; Path('build.out').write_text(Path('input').read_text())"]
        deploy = [sys.executable, "-c", "from pathlib import Path; Path('deployed.out').write_text(Path('build.out').read_text())"]
        clean = [sys.executable, "-c", "from pathlib import Path; Path('build.out').unlink()"]
        self.load(f'''
[sources.common]
url = {json.dumps(shared.as_uri())}
path = "source/common"
default = false
[tasks.gnb]
source = {{url={json.dumps(gnb.as_uri())}, path="source/ran/gnb", branch="main", groups=["radio"]}}
sources = ["common"]
build_commands = {json.dumps([build])}
clean_commands = {json.dumps([clean])}
deploy_commands = {json.dumps([deploy])}
[tasks.open5gs]
source = {{url={json.dumps(core.as_uri())}, path="source/core/open5gs", branch="main", groups=["core"]}}
sources = ["common"]
build_commands = {json.dumps([build])}
deploy_commands = {json.dumps([deploy])}
[tasks.experimental]
source = {{url={json.dumps(optional.as_uri())}, default=false, groups=["radio"]}}
build_commands = [["echo","experimental"]]
''')
        plan = self.cli_plan("download", "all")
        self.assertEqual(plan["requested"], "clone.all")
        self.assertEqual(len(plan["steps"]), 3)
        self.assertFalse((self.root / "source").exists())
        self.run_task("download", "core")
        self.assertTrue((self.root / "source/core/open5gs/input").exists())
        self.assertTrue((self.root / "source/common/input").exists())
        self.assertFalse((self.root / "source/ran/gnb").exists())
        self.run_task("download")
        self.assertTrue((self.root / "source/ran/gnb/input").exists())
        self.assertFalse((self.root / "source/experimental").exists())
        self.run_task("build")
        self.assertEqual((self.root / "source/ran/gnb/build.out").read_text(), "gnb")
        self.assertEqual((self.root / "source/core/open5gs/build.out").read_text(), "core")
        self.assertFalse((self.root / "source/core/open5gs/deployed.out").exists())
        self.run_task("deploy", "core")
        self.assertEqual((self.root / "source/core/open5gs/deployed.out").read_text(), "core")
        self.assertFalse((self.root / "source/ran/gnb/deployed.out").exists())
        self.run_task("clean", "gnb")
        self.assertFalse((self.root / "source/ran/gnb/build.out").exists())
        checkout = self.root / "source/core/open5gs"
        old = self.git(checkout, "rev-parse", "HEAD")
        (checkout / "input").write_text("local dirty")
        (core / "input").write_text("new upstream")
        subprocess.run(["git", "-C", str(core), "-c", "user.name=Fixture",
                        "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
                        "commit", "-qam", "new"], check=True)
        self.run_task("update", "core")
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), old)
        self.assertNotEqual(self.git(checkout, "rev-parse", "origin/main"), old)
        self.assertEqual((checkout / "input").read_text(), "local dirty")
        self.run_task("download", "experimental")
        self.assertTrue((self.root / "source/experimental").exists())

    def test_advanced_module_operation_reuses_native_targets_and_transfers(self):
        self.load('''
[transfer_history]
enabled=true
[targets.lab]
kind="ssh"
host="dev@example.invalid"
workdir="/srv/demo"
[tasks.gnb]
source={path="src", groups=["radio"]}
build_commands=[["make","-j4"]]
[tasks.gnb.deploy]
target="lab"
commands=[["./activate.sh"]]
transfers=[{kind="rsync",target="lab",source="dist/gnb",destination="stage/gnb"}]
''')
        plan = self.cli_plan("deploy", "radio")
        self.assertEqual([s["target_kind"] for s in plan["steps"]], ["transfer", "ssh"])
        self.assertEqual(plan["steps"][0]["transfer_info"]["sources"], ["dist/gnb"])
        self.assertEqual(plan["steps"][0]["task"], "deploy.gnb")
        self.assertIn("cd /srv/demo ", plan["steps"][1]["argv"][-1])
        self.assertFalse((self.base / "state").exists())

    def test_explicit_group_override_and_backend_coexistence(self):
        project = self.load('''
[backend]
command="echo legacy"
actions=["clone", "update"]
[tasks.one]
source={url="https://example.invalid/one.git"}
build_commands=[["echo","one"]]
[tasks.two]
source={path="two"}
build_commands=[["echo","two"]]
[tasks."build.all"]
dependencies=["build.two","build.one"]
''')
        self.assertEqual([s.task for s in make_plan(project, "build.all").steps],
                         ["build.two", "build.one"])
        self.assertEqual(project.backend_actions, ("clone", "update"))
        self.assertEqual(self.cli_plan("download", "one")["tasks"], ["source.download.one", "download.one"])
        self.assertEqual(self.cli_plan("clone", "one")["steps"][0]["argv"], ["echo", "legacy", "clone", "one"])

    def test_configured_single_command_can_own_business_arguments(self):
        self.load('''
[tasks.open5gs]
source={path="core", groups=["core"]}
cwd="."
forward_args=true
build_commands=[["echo","build","core"]]
deploy_commands=[["echo","deploy","core"]]
[tasks.gnb]
source={path="ran", groups=["radio"]}
forward_args=true
build_commands=[["echo","build","ran"]]
[tasks."build.all"]
commands=[["echo","build","all"]]
forward_args=true
''')
        for invocation, expected in (
            (("build", "core", "--platform", "phytium", "--jobs", "8"),
             ["echo", "build", "core", "--platform", "phytium", "--jobs", "8"]),
            (("build", "--json", "gnb", "--tag", "with space"),
             ["echo", "build", "ran", "--tag", "with space"]),
            (("build", "--platform", "phytium"), ["echo", "build", "all", "--platform", "phytium"]),
            (("deploy", "core", "--host", "dev@example.invalid", "--", "--check"),
             ["echo", "deploy", "core", "--host", "dev@example.invalid", "--check"]),
        ):
            self.assertEqual(self.cli_plan(*invocation)["steps"][0]["argv"], expected)
        with self.assertRaises(SystemExit):
            self.call("plan", "build", "misspelled", "--platform", "phytium")

    def test_docker_source_uses_explicit_pull_recipe(self):
        digest = "sha256:" + "a" * 64
        self.load(f'''
[tasks.builder]
source = {{type="docker", url="registry.example.invalid/tool/builder@{digest}", platform="linux/amd64", groups=["deps"], default=false}}
build_commands = [["echo","builder ready"]]
[tasks.runtime]
source = {{type="docker", url="registry.example.invalid/app/runtime:1", platform="linux/arm64", groups=["deps"]}}
[tasks.library]
source = {{type="git", url="https://example.invalid/library.git", groups=["deps"]}}
''')
        plan = self.cli_plan("download", "builder")
        self.assertEqual(plan["steps"][0]["argv"],
                         ["docker", "pull", "--platform", "linux/amd64", f"registry.example.invalid/tool/builder@{digest}"])
        self.assertEqual(self.cli_plan("build", "builder")["steps"][0]["cwd"], str(self.root))
        self.assertEqual(self.cli_plan("download", "all")["tasks"],
                         ["source.clone.runtime", "source.clone.library", "clone.all"])
        self.assertEqual(self.cli_plan("update", "runtime")["steps"][0]["argv"],
                         ["docker", "pull", "--platform", "linux/arm64", "registry.example.invalid/app/runtime:1"])
        fake = self.base / "bin"
        fake.mkdir()
        docker = fake / "docker"
        docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > pulled.txt\n')
        docker.chmod(0o700)
        with patch.dict(os.environ, {"PATH": str(fake) + os.pathsep + os.environ["PATH"]}):
            self.run_task("download", "builder")
        self.assertIn("pull\n--platform\nlinux/amd64\n", (self.root / "pulled.txt").read_text())
        self.assertFalse((self.root / "source/builder").exists())

    def test_validation_rejects_ambiguous_or_invalid_module_declarations(self):
        invalid = [
            '[tasks.all]\nbuild_commands=[["true"]]',
            '[tasks.x]\nsource={path="../outside"}\nbuild_commands=[["true"]]',
            '[tasks.x]\nsource={path="/outside"}\nbuild_commands=[["true"]]',
            '[tasks.x]\nsource={path="a",branch="main"}\nbuild_commands=[["true"]]',
            '[tasks.x]\nsource={url="https://user:password@example.invalid/x"}',
            '[tasks.x]\nsources=["missing"]\nbuild_commands=[["true"]]',
            '[tasks.x]\nsource={path="x"}',
            '[tasks.x]\nbuild_commands=[["true"]]\ndefault=1',
            '[tasks.x]\nbuild_commands=[["true"]]\ngroups=["all"]',
            '[tasks.x]\nbuild_commands=[["true"]]\ncommands=[["true"]]',
            '[tasks.x]\nbuild_commands=[["true"]]\n[tasks.x.build]\ncommands=[["true"]]',
            '[tasks.x]\nbuild_commands=[["true"]]\n[commands]\n"build.x"="true"',
            '[tasks.x]\nbuild_commands=[["true"]]\n[backend]\ncommand="echo"\nactions=["build"]',
            '[tasks.x]\nsource={url="https://example.invalid/x"}\n[aliases]\n"download.x"="clone.x"',
            '[tasks.x]\nsource={url="https://example.invalid/x"}\n[sources.x]\nurl="https://example.invalid/x"',
            '[tasks.x]\nbuild_commands=[["true"]]\ngroups=["y"]\n[tasks.y]\nbuild_commands=[["true"]]',
            '[tasks.x]\nsource={type="docker",url="ubuntu"}',
            '[tasks.x]\nsource={type="docker",url="ubuntu:22.04",branch="main"}',
            '[tasks.x]\nsource={type="docker",url="ubuntu:22.04",path="source/x"}',
            '[tasks.x]\nsource={type="docker",url="ubuntu:22.04",platform="bad"}',
            '[tasks.x]\nsource={type="unknown",url="example.invalid"}',
            '[tasks.x]\nforward_args=true\nbuild_commands=[["true"],["true"]]',
        ]
        for config in invalid:
            with self.subTest(config=config), self.assertRaises(DevtoolError):
                self.load(config)
