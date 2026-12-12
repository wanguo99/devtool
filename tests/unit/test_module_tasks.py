"""Single-table module orchestration; use the same native task/source engine."""
import contextlib
import io
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.profile import encode_document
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
        self.config.write_bytes(encode_document(config))
        return read_project(self.config)

    def cli_plan(self, *args):
        code, output, error = self.call("plan", *args)
        self.assertEqual(code, 0, error)
        return json.loads(output)

    def run_task(self, *args):
        code, output, error = self.call(*args)
        self.assertEqual(code, 0, output + error)

    def test_module_download_closure_includes_promoted_requirements_and_build_image(self):
        self.load({"tasks": {
            "worker": {"source": {"url": "https://example.invalid/worker"},
                       "required_sources": ["lib"], "source_dependencies": ["lib", "plugin"],
                       "build_image_source": "base",
                       "build_commands": [["echo", "{{source.image_digest}}"]]},
            "lib": {"source": {"url": "https://example.invalid/lib"}, "source_dependencies": ["plugin"]},
            "plugin": {"default": False, "source": {"url": "https://example.invalid/plugin"}},
            "base": {"default": False, "source": {"type": "docker",
                      "url": "example.invalid/base@sha256:" + "1" * 64}},
        }})
        for name in ("worker", "all"):
            plan = self.cli_plan("download", name)
            self.assertEqual([s["task"] for s in plan["steps"]],
                             ["source.download." + ref for ref in ("worker", "lib", "plugin", "base")])
        self.assertEqual(self.cli_plan("build", "worker")["steps"][0]["argv"], ["echo", "sha256:" + "1" * 64])

    def test_download_only_dependencies_follow_component_and_refresh_selection(self):
        self.load({"tasks": {
            "workers": {"worker": {
                "source": {"url": "https://example.invalid/worker"},
                "source_dependencies": ["lib"],
                "download_dependencies": ["base"],
                "build_commands": [["echo", "build"]],
            }},
            "lib": {"source": {"url": "https://example.invalid/lib"}},
            "base": {"default": False, "source": {"type": "docker", "url": "example.invalid/base:1"}},
            "extras": {"tool": {"default": False, "source": {"url": "https://example.invalid/tool"}}},
        }})
        for selection in ("worker", "workers", "all"):
            for flag, action in (([], "download"), (["--refresh"], "refresh")):
                plan = self.cli_plan("download", selection, *flag)
                self.assertEqual([s["task"] for s in plan["steps"]],
                                 [f"source.{action}.{name}" for name in ("worker", "lib", "base")])
        self.assertEqual(self.cli_plan("download", "tool")["steps"][0]["task"], "source.download.tool")
        self.assertEqual(self.cli_plan("download", "extras")["steps"][0]["task"], "source.download.tool")
        self.assertEqual([s["task"] for s in self.cli_plan("build", "worker")["steps"]], ["build.worker"])

    def test_invalid_download_dependencies(self):
        for value in ("x", ["missing"], ["x"], ["dep", "dep"], ["old"]):
            with self.subTest(value=value), self.assertRaises(DevtoolError):
                self.load({"tasks": {
                    "x": {"source": {"url": "https://example.invalid/x"}, "download_dependencies": value},
                    "dep": {"source": {"url": "https://example.invalid/dep"}},
                    "old": {"status": "disabled", "source": {"url": "https://example.invalid/disabled"}},
                }})

    def test_module_commands_groups_and_explicit_clean(self):
        config = {'defaults': {'env': {'COMMON': 'global'}},
             'tasks': {'apps': {'frontend': {'source': {'path': 'web'},
                                    'env': {'MODE': 'release'},
                                    'build_commands': [['echo', 'build-web']],
                                    'clean_commands': [['echo', 'clean-web']],
                                    'deploy_commands': [['echo', 'deploy-web']],
                                    'deploy': {'cwd': '.', 'env': {'MODE': 'deploy'}}},
                       'backend': {'source': {'path': 'server'},
                                   'build_commands': [['echo', 'build-server']],
                                   'deploy_commands': [['echo', 'deploy-server']]},
                       'tools': {'default': False,
                                 'source': {'path': 'tools'},
                                 'build_commands': [['echo', 'build-tools']]}}},
             'commands': {'doctor': 'echo ready'}}
        project = self.load(config)
        self.assertEqual(project.tasks["build.frontend"].cwd, ".")
        self.assertEqual(project.tasks["deploy.frontend"].cwd, ".")
        self.assertEqual(project.tasks["deploy.frontend"].env, {"COMMON": "global", "MODE": "deploy"})
        self.assertEqual([s["task"] for s in self.cli_plan("build")["steps"]],
                         ["build.frontend", "build.backend"])
        self.assertEqual([s["task"] for s in self.cli_plan("build", "apps")["steps"]],
                         ["build.frontend", "build.backend", "build.tools"])
        single = self.cli_plan("build", "tools")
        self.assertEqual(single["steps"][0]["cwd"], str(self.root))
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

    @unittest.skipUnless(shutil.which("make") and shutil.which("bash"), "make and bash required")
    def test_direct_make_and_independent_deployment_script(self):
        component = self.root / "service"
        component.mkdir()
        (component / "Makefile").write_text("all:\n\t@touch built\nclean:\n\t@rm -f built\n")
        scripts = self.root / "scripts"
        scripts.mkdir()
        (scripts / "deploy.sh").write_text('#!/bin/bash\nprintf "%s" "$1" > service/deployed\n')
        self.load({"tasks": {"service": {
            "source": {"path": "service"},
            "build_commands": [["make", "-C", "service"]],
            "clean_commands": [["make", "-C", "service", "clean"]],
            "deploy_commands": [["bash", "scripts/deploy.sh"]],
            "forward_args": True,
        }}})
        plan = self.cli_plan("deploy", "service", "candidate with spaces")
        self.assertEqual(plan["steps"][0]["argv"],
                         ["bash", "scripts/deploy.sh", "candidate with spaces"])
        self.assertFalse((component / "deployed").exists())
        self.run_task("deploy", "service", "candidate with spaces")
        self.assertEqual((component / "deployed").read_text(), "candidate with spaces")
        self.assertFalse((component / "built").exists())
        self.run_task("build", "service")
        self.assertTrue((component / "built").exists())
        self.run_task("clean", "service")
        self.assertFalse((component / "built").exists())
        self.assertTrue((component / "deployed").exists())

    def test_user_style_task_table_defaults_to_source_name(self):
        self.load({'tasks': {'core': {'open5gs': {'source': {'url': 'ssh://git@example.invalid/team/open5gs.git',
                                              'branch': 'main'},
                                   'build_commands': [['python3', 'build.py']],
                                   'clean_commands': [['python3', 'clean.py']],
                                   'deploy_commands': [['python3', 'deploy.py']]}}}})
        self.assertEqual(self.cli_plan("download", "core")["tasks"],
                         ["source.download.open5gs", "download.core"])
        for operation in ("build", "clean", "deploy"):
            plan = self.cli_plan(operation, "core")
            self.assertEqual(plan["steps"][0]["task"], f"{operation}.open5gs")
            self.assertEqual(plan["steps"][0]["cwd"], str(self.root))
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
        build = [sys.executable, "-c", "import sys; from pathlib import Path; p=Path(sys.argv[1]); (p/'build.out').write_text((p/'input').read_text())"]
        deploy = [sys.executable, "-c", "import sys; from pathlib import Path; p=Path(sys.argv[1]); (p/'deployed.out').write_text((p/'build.out').read_text())"]
        clean = [sys.executable, "-c", "import sys; from pathlib import Path; (Path(sys.argv[1])/'build.out').unlink()"]
        self.load({
            "tasks": {
                "common": {"source": {"url": shared.as_uri(), "path": "source/common"}, "default": False},
                "radio": {
                    "gnb": {"source": {"url": gnb.as_uri(), "path": "source/ran/gnb", "branch": "main"},
                            "source_dependencies": ["common"],
                            "build_commands": [[*build, "source/ran/gnb"]],
                            "clean_commands": [[*clean, "source/ran/gnb"]],
                            "deploy_commands": [[*deploy, "source/ran/gnb"]]},
                    "experimental": {"source": {"url": optional.as_uri(), "default": False},
                                     "build_commands": [["echo", "experimental"]]}
                },
                "core": {
                    "open5gs": {"source": {"url": core.as_uri(), "path": "source/core/open5gs", "branch": "main"},
                                "source_dependencies": ["common"],
                                "build_commands": [[*build, "source/core/open5gs"]],
                                "deploy_commands": [[*deploy, "source/core/open5gs"]]}
                }
            }
        })
        plan = self.cli_plan("download", "all")
        self.assertEqual(plan["requested"], "download.all")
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
        self.run_task("download", "core", "--refresh")
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), old)
        self.assertNotEqual(self.git(checkout, "rev-parse", "origin/main"), old)
        self.assertEqual((checkout / "input").read_text(), "local dirty")
        self.run_task("download", "experimental")
        self.assertTrue((self.root / "source/experimental").exists())

    def test_advanced_module_operation_reuses_native_targets_and_transfers(self):
        self.load({'transfer_history': {'enabled': True},
             'targets': {'lab': {'kind': 'ssh', 'host': 'dev@example.invalid', 'workdir': '/srv/demo'}},
             'tasks': {'radio': {'gnb': {'source': {'path': 'src'},
                               'build_commands': [['make', '-j4']],
                               'deploy': {'target': 'lab',
                                          'commands': [['./activate.sh']],
                                          'transfers': [{'kind': 'rsync',
                                                         'target': 'lab',
                                                         'source': 'dist/gnb',
                                                         'destination': 'stage/gnb'}]}}}}})
        plan = self.cli_plan("deploy", "radio")
        self.assertEqual([s["target_kind"] for s in plan["steps"]], ["transfer", "ssh"])
        self.assertEqual(plan["steps"][0]["transfer_info"]["sources"], ["dist/gnb"])
        self.assertEqual(plan["steps"][0]["task"], "deploy.gnb")
        self.assertIn("cd /srv/demo ", plan["steps"][1]["argv"][-1])
        self.assertFalse((self.base / "state").exists())

    def test_explicit_group_override_and_native_download(self):
        project = self.load({'tasks': {'one': {'source': {'url': 'https://example.invalid/one.git'},
                               'build_commands': [['echo', 'one']]},
                       'two': {'source': {'path': 'two'}, 'build_commands': [['echo', 'two']]},
                       'all': {'build': {'dependencies': ['build.two', 'build.one']}}}})
        self.assertEqual([s.task for s in make_plan(project, "build.all").steps],
                         ["build.two", "build.one"])
        self.assertEqual(self.cli_plan("download", "one")["tasks"], ["source.download.one", "download.one"])

    def test_configured_single_command_can_own_business_arguments(self):
        self.load({'tasks': {'core': {'open5gs': {'source': {'path': 'core'},
                                   'forward_args': True,
                                   'build_commands': [['echo', 'build', 'core']],
                                   'deploy_commands': [['echo', 'deploy', 'core']]}},
                       'radio': {'gnb': {'source': {'path': 'ran'},
                               'forward_args': True,
                               'build_commands': [['echo', 'build', 'ran']]}},
                       'all': {'build_commands': [['echo', 'build', 'all']], 'forward_args': True}}})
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

    def test_nested_groups_select_descendants_without_changing_checkout_paths(self):
        self.load({"tasks": {"radio": {
            "gnb": {
                "oai": {"source": {"url": "https://example.invalid/oai.git"},
                        "build_commands": [["make", "-C", "source/oai"]]},
            },
            "library": {"source": {"url": "https://example.invalid/library.git",
                                   "path": "vendor/special-library"}},
            "retired": {"status": "disabled", "source": {"url": "https://example.invalid/old.git"}},
        }}})
        for selection in ("radio", "gnb", "oai"):
            plan = self.cli_plan("build", selection)
            self.assertEqual(plan["steps"][0]["argv"], ["make", "-C", "source/oai"])
            self.assertEqual(plan["steps"][0]["cwd"], str(self.root))
        def checkout_paths(selection):
            return [step["argv"][step["argv"].index("--path") + 1]
                    for step in self.cli_plan("download", selection)["steps"]]
        self.assertEqual(checkout_paths("radio"), ["source/oai", "vendor/special-library"])
        self.assertEqual(checkout_paths("gnb"), ["source/oai"])
        self.assertEqual(checkout_paths("library"), ["vendor/special-library"])
        self.assertFalse((self.root / "source").exists())

    def test_update_is_service_recipe_and_refresh_is_source_only(self):
        origin = self.repo("service")
        self.load({"tasks": {"services": {"api": {
            "source": {"url": origin.as_uri()},
            "build_commands": [["echo", "build"]],
            "deploy_commands": [["echo", "deploy"]],
            "start_commands": [["echo", "start"]],
            "stop_commands": [["echo", "stop"]],
            "update_commands": [["echo", "upgrade"]],
        }}}})
        for action, verb in (("build", "build"), ("deploy", "deploy"), ("start", "start"),
                             ("stop", "stop"), ("update", "upgrade")):
            self.assertEqual(self.cli_plan(action, "services")["steps"][0]["argv"], ["echo", verb])
        plan = self.cli_plan("download", "services", "--refresh")
        self.assertEqual(plan["requested"], "download-refresh.services")
        self.assertEqual(plan["steps"][0]["task"], "source.refresh.api")
        self.assertIn("update", plan["steps"][0]["argv"])
        self.assertFalse((self.root / "source").exists())

    def test_docker_source_uses_explicit_pull_recipe(self):
        digest = "sha256:" + "a" * 64
        self.load({"tasks": {
            "deps": {
                "builder": {"source": {"type": "docker", "url": f"registry.example.invalid/tool/builder@{digest}",
                                       "platform": "linux/amd64", "default": False},
                            "build_commands": [["echo", "builder ready"]]},
                "runtime": {"source": {"type": "docker", "url": "registry.example.invalid/app/runtime:1",
                                       "platform": "linux/arm64"}},
                "library": {"source": {"type": "git", "url": "https://example.invalid/library.git"}}
            }
        }})
        plan = self.cli_plan("download", "builder")
        self.assertEqual(plan["steps"][0]["argv"],
                         ["docker", "pull", "--platform", "linux/amd64", f"registry.example.invalid/tool/builder@{digest}"])
        self.assertEqual(self.cli_plan("build", "builder")["steps"][0]["cwd"], str(self.root))
        self.assertEqual(self.cli_plan("download", "all")["tasks"],
                         ["source.download.runtime", "source.download.library", "download.all"])
        self.assertEqual(self.cli_plan("download", "runtime", "--refresh")["steps"][0]["argv"],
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
            {'tasks': {'all': {'source': {'url': 'https://example.invalid/x'}, 'build_commands': [['true']]}}},
            {'tasks': {'x': {'source': {'path': '../outside'}, 'build_commands': [['true']]}}},
            {'tasks': {'x': {'source': {'path': '/outside'}, 'build_commands': [['true']]}}},
            {'tasks': {'x': {'source': {'path': 'a', 'branch': 'main'}, 'build_commands': [['true']]}}},
            {'tasks': {'x': {'source': {'url': 'https://user:password@example.invalid/x'}}}},
            {'tasks': {'x': {'source_dependencies': ['missing'], 'build_commands': [['true']]}}},
            {'tasks': {'x': {'source': {'path': 'x'}}}},
            {'tasks': {'x': {'build_commands': [['true']], 'default': 1}}},
            {'tasks': {'x': {'build_commands': [['true']], 'groups': ['all']}}},
            {'tasks': {'x': {'source': {'url': 'https://example.invalid/x', 'groups': ['all']}}}},
            {'tasks': {'x': {'build_commands': [['true']], 'cwd': '.'}}},
            {'tasks': {'a': {'x': {'build_commands': [['true']]}}, 'b': {'x': {'build_commands': [['true']]}}}},
            {'tasks': {'all': {'x': {'build_commands': [['true']]}}}},
            {'tasks': {'x': {'build_commands': [['true']], 'commands': [['true']]}}},
            {'tasks': {'x': {'build_commands': [['true']], 'build': {'commands': [['true']]}}}},
            {'tasks': {'x': {'build_commands': [['true']]}}, 'commands': {'build.x': 'true'}},
            {'tasks': {'x': {'build_commands': [['true']]}},
             'backend': {'command': 'echo', 'actions': ['build']}},
            {'tasks': {'x': {'source': {'url': 'https://example.invalid/x'}}},
             'aliases': {'download.x': 'download.x'}},
            {'tasks': {'x': {'source': {'url': 'https://example.invalid/x'}}},
             'sources': {'x': {'url': 'https://example.invalid/x'}}},
            {'tasks': {'x': {'build_commands': [['true']], 'groups': ['y']},
                       'y': {'build_commands': [['true']]}}},
            {'tasks': {'x': {'source': {'type': 'docker', 'url': 'ubuntu'}}}},
            {'tasks': {'x': {'source': {'type': 'docker', 'url': 'ubuntu:22.04', 'branch': 'main'}}}},
            {'tasks': {'x': {'source': {'type': 'docker', 'url': 'ubuntu:22.04', 'path': 'source/x'}}}},
            {'tasks': {'x': {'source': {'type': 'docker', 'url': 'ubuntu:22.04', 'platform': 'bad'}}}},
            {'tasks': {'x': {'source': {'type': 'unknown', 'url': 'example.invalid'}}}},
            {'tasks': {'x': {'forward_args': True, 'build_commands': [['true'], ['true']]}}},
            {'tasks': {'x': {'status': 'inactive', 'source': {'url': 'https://example.invalid/x'}}}},
            {'tasks': {'x': {'status': False, 'build_commands': [['true']]}}},
            {'tasks': {'x': {'source_dependencies': ['old'], 'build_commands': [['true']]},
                       'old': {'status': 'disabled', 'source': {'url': 'https://example.invalid/old'}}}},
            {'tasks': {'x': {'source': {'url': 'https://example.invalid/x'}, 'source_dependencies': ['y']},
                       'y': {'source': {'url': 'https://example.invalid/y'}, 'source_dependencies': ['x']}}},
        ]
        for config in invalid:
            with self.subTest(config=config), self.assertRaises(DevtoolError):
                self.load(config)

    def test_disabled_tasks_are_not_executable_or_selected(self):
        self.load({"tasks": {
            "core": {"active": {"source": {"url": "https://example.invalid/active", "path": "src"},
                       "status": "enabled", "build_commands": [["echo", "active"]],
                       "status_commands": [["echo", "healthy"]]},
            "old": {"source": {"url": "https://example.invalid/old", "path": "src"},
                    "status": "disabled", "build_commands": [["echo", "old"]],
                    "deploy_commands": [["echo", "old-deploy"]]}},
            "optional": {"source": {"type": "docker", "url": "example.invalid/builder:1"},
                         "default": False},
            "retired-command": {"status": "disabled", "commands": [["echo", "retired"]]}
        }})
        self.assertEqual(len(self.cli_plan("download", "core")["steps"]), 1)
        self.assertEqual(len(self.cli_plan("download", "all")["steps"]), 1)
        self.assertEqual(self.cli_plan("build", "all")["steps"][0]["argv"], ["echo", "active"])
        self.assertEqual(self.cli_plan("status", "active")["steps"][0]["argv"], ["echo", "healthy"])
        self.assertEqual(self.cli_plan("download", "optional")["steps"][0]["argv"][0], "docker")
        for args in (("plan", "download", "old"), ("build", "old"), ("deploy", "old"),
                     ("task", "build.old"), ("task", "retired-command")):
            code, _, error = self.call(*args)
            self.assertNotEqual(code, 0, error)
        code, out, error = self.call("validate")
        self.assertEqual(code, 0, error)
        self.assertEqual(json.loads(out)["disabled_tasks"], ["old", "retired-command"])
        self.assertFalse((self.base / "state").exists())
        self.assertFalse((self.root / "src").exists())

    def test_transitive_source_dependencies_across_tasks(self):
        self.load({"tasks": {
            "app": {"source": {"url": "https://example.invalid/app"}, "source_dependencies": ["lib"]},
            "lib": {"source": {"url": "https://example.invalid/lib"}, "source_dependencies": ["builder"], "default": False},
            "builder": {"source": {"type": "docker", "url": "example.invalid/builder:1"}, "default": False}
        }})
        for selection in ("app", "all"):
            self.assertEqual(len(self.cli_plan("download", selection)["steps"]), 3)
        self.assertEqual(len(self.cli_plan("download", "lib")["steps"]), 2)

    def test_disabled_task_blocks_native_module_selection(self):
        self.load({"tasks": {"old": {"status": "disabled", "source": {"url": "https://example.invalid/old"}},
                             "new": {"source": {"url": "https://example.invalid/new"}}}})
        code, _, error = self.call("plan", "download", "old")
        self.assertNotEqual(code, 0)
        self.assertIn("disabled", error)
        self.assertEqual(self.cli_plan("download", "new")["tasks"], ["source.download.new", "download.new"])
        project = self.load({"tasks": {"old": {"status": "disabled", "build_commands": [["false"]]}}})
        self.assertEqual(project.tasks, {})
        self.assertEqual(self.call("validate")[0], 0)
