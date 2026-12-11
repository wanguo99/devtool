"""Deploy preparation is explicit, ordered, and never clones target sources."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.profile import encode_document
from devtool_core.cli import main
from devtool_core.config import read_project
from devtool_core.delivery import bootstrap
from devtool_core.model import DevtoolError, Target
from devtool_core.planning.planner import make_plan
from devtool_core.runtime.naming import OWNER_PATH, local_origin, workspace_origin


class DeployPreparationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "project"
        self.root.mkdir()
        self.state = patch.dict(os.environ, {"DEVTOOL_STATE_HOME": str(Path(tmp.name) / "state")})
        self.state.start()
        self.addCleanup(self.state.stop)
        self.config = self.root / "devtool.toml"
        self.script = self.root / "rollout.sh"
        self.script.write_text("#!/bin/sh\nprintf ready\\n\n")
        self.script.chmod(0o755)
        self.image = "registry.invalid/base@sha256:" + "a" * 64
        self.data = {
            "prefixes": {"workdir": "/srv", "image": "demo", "container": "demo"},
            "parameters": {"host": {"default": "lab@example.invalid"}, "workdir": {"default": ""}},
            "options": {"host": "host", "workdir": "workdir"},
            "targets": {"lab": {"kind": "ssh", "host": "{{host}}", "workdir": "{{workdir}}"}},
            "tasks": {"all": {"build_commands": [["true"]], "deploy": {
                "target": "lab", "prepare": {"files": ["rollout.sh"], "dependencies": {"tools": ["sh"],
                    "images": [{"image": self.image, "platform": "linux/arm64"}]}},
                "transfers": [{"kind": "rsync", "target": "lab", "source": "dist/payload", "destination": "payload"}],
                "commands": [["./rollout.sh"]]}}}}
        self.config.write_bytes(encode_document(self.data))

    def call(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(["--project", str(self.root), *args])
        return rc, out.getvalue(), err.getvalue()

    def test_deploy_plan_prepares_first_and_reuses_resolved_workdir(self):
        with patch.object(bootstrap, "prepare", side_effect=AssertionError("no SSH during planning")):
            rc, out, err = self.call("plan", "deploy", "--host", "lab@example.invalid")
        self.assertEqual(rc, 0, err)
        steps = json.loads(out)["steps"]
        self.assertEqual(len(steps), 3)
        prep, transfer, command = [s["argv"] for s in steps]
        self.assertIn("prepare-remote", prep)
        self.assertIn("--shared-root", prep)
        directory = prep[prep.index("--workdir") + 1]
        self.assertTrue(directory.startswith("/srv/devtool-workdir/"))
        self.assertEqual(transfer[transfer.index("--workdir") + 1], directory)
        self.assertEqual(transfer[transfer.index("--engine") + 1], "./devtool")
        self.assertIn(directory, command[-1])
        self.assertIn("DEVTOOL_USER_PREFIX_CONTAINER=demo-", command[-1])
        self.assertIn(self.image, prep[prep.index("--image-dependency") + 1])
        rc, out, err = self.call("plan", "deploy", "--workdir", "/srv/explicit")
        self.assertEqual(rc, 0, err)
        prep = json.loads(out)["steps"][0]["argv"]
        self.assertEqual(prep[prep.index("--workdir") + 1], "/srv/explicit")
        self.assertNotIn("--shared-root", prep)
        self.assertEqual(len(make_plan(read_project(self.config), "build.all").steps), 1)
        self.assertFalse((self.root / "dist").exists())

    def test_local_deploy_script_gets_prepared_remote_identity(self):
        task = self.data["tasks"]["all"]["deploy"]
        task["target"] = "local"
        task["prepare"]["target"] = "lab"
        task["commands"] = [["echo", "deploy"]]
        self.config.write_bytes(encode_document(self.data))
        plan = make_plan(read_project(self.config), "deploy.all")
        env = plan.steps[-1].env
        self.assertIn("DEVTOOL_REMOTE_WORKDIR", env)
        self.assertEqual(env["DEVTOOL_REMOTE_HOST"], "lab@example.invalid")
        self.assertEqual(env["DEVTOOL_REMOTE_ENGINE"], env["DEVTOOL_REMOTE_WORKDIR"] + "/devtool")
        self.assertEqual(len(env["DEVTOOL_WORKSPACE_ID"]), 64)
        task["forward_args"] = True
        self.config.write_bytes(encode_document(self.data))
        rc, out, err = self.call("plan", "deploy", "--host", "other@example.invalid", "--workdir", "/srv/other", "--tag", "candidate")
        self.assertEqual(rc, 0, err)
        planned = json.loads(out)["steps"][-1]
        self.assertEqual(planned["env"]["DEVTOOL_REMOTE_HOST"], "other@example.invalid")
        self.assertEqual(planned["env"]["DEVTOOL_REMOTE_WORKDIR"], "/srv/other")
        self.assertEqual(planned["argv"][-2:], ["--tag", "candidate"])

    def setup_target(self):
        root = self.root.parent / "target"
        root.mkdir(mode=0o700)
        owner_path = root / OWNER_PATH
        owner_path.parent.mkdir(mode=0o700)
        target = Target("lab", "ssh", str(root), "lab@example.invalid")
        owner = workspace_origin(self.root, target, local_origin())
        owner_path.write_text(json.dumps(owner.receipt()))
        owner_path.chmod(0o600)
        return root, owner.workspace_id

    def test_bundle_install_reuse_update_and_preserve_private_files(self):
        root, identity = self.setup_target()
        (root / "private").write_text("preserve")
        nested = self.root / "profiles" / "lab.toml"
        nested.parent.mkdir()
        nested.write_text(self.config.read_text())
        def install():
            data = bootstrap.bundle(self.root, nested, ["rollout.sh"])
            files = bootstrap.decode_bundle(data, bootstrap.digest(data))
            return bootstrap.install_files(root, files, identity)
        self.assertEqual(install(), 3)
        self.assertEqual(install(), 0)
        self.assertEqual((root / "profiles/lab.toml").read_bytes(), nested.read_bytes())
        self.assertEqual((root / "devtool.toml").read_bytes(), nested.read_bytes())
        self.assertEqual((root / "rollout.sh").stat().st_mode & 0o777, 0o755)
        self.script.write_text("#!/bin/sh\nprintf changed\\n\n")
        self.assertEqual(install(), 1)
        self.assertEqual((root / "private").read_text(), "preserve")
        (root / "rollout.sh").write_text("private change")
        nested.write_text('[commands]\ndoctor = "true"\n')
        old = (root / "devtool.toml").read_bytes()
        with self.assertRaisesRegex(DevtoolError, "refusing to overwrite"):
            install()
        self.assertEqual((root / "devtool.toml").read_bytes(), old)
        self.assertEqual((root / "rollout.sh").read_text(), "private change")

    def test_preparation_rejects_unmanaged_links_git_and_missing_sources(self):
        root, identity = self.setup_target()
        data = bootstrap.bundle(self.root, self.config, ["rollout.sh"])
        files = bootstrap.decode_bundle(data, bootstrap.digest(data))
        with self.assertRaisesRegex(DevtoolError, "identity differs"):
            bootstrap.install_files(root, files, "different")
        (root / "rollout.sh").symlink_to(self.script)
        with self.assertRaises(DevtoolError):
            bootstrap.install_files(root, files, identity)
        self.assertFalse((root / "devtool.toml").exists())
        (root / "rollout.sh").unlink()
        (root / ".git").mkdir()
        with self.assertRaisesRegex(DevtoolError, "non-Git"):
            bootstrap.install_files(root, files, identity)
        for name in ("../unsafe", ".git/config", "devtool", ".devtool-bootstrap/owner.json"):
            with self.assertRaises(DevtoolError):
                bootstrap.bundle(self.root, self.config, [name])
        with patch.object(bootstrap, "prepare") as setup:
            with self.assertRaisesRegex(DevtoolError, "regular file"):
                bootstrap.prepare_remote(self.root, self.config, Target("lab", "ssh", str(root), "lab@example.invalid"),
                                         None, ["missing.sh"], [], [])
            setup.assert_not_called()

    def test_dependency_pull_only_when_missing_and_verify_identity(self):
        desired = {"Os": "linux", "Architecture": "arm64", "RepoDigests": [self.image]}
        deps = [{"image": self.image, "platform": "linux/arm64"}]
        with patch.object(bootstrap.shutil, "which", return_value="/bin/docker"), \
             patch.object(bootstrap, "inspect_dependency", side_effect=[None, desired]) as inspect, \
             patch.object(bootstrap, "run_checked") as run:
            self.assertEqual(bootstrap.prepare_dependencies([], deps), [self.image])
            run.assert_called_once_with(["docker", "pull", "--platform", "linux/arm64", self.image])
            self.assertEqual(inspect.call_count, 2)
        with patch.object(bootstrap.shutil, "which", return_value="/bin/docker"), \
             patch.object(bootstrap, "inspect_dependency", return_value=desired), patch.object(bootstrap, "run_checked") as run:
            self.assertEqual(bootstrap.prepare_dependencies([], deps), [])
            run.assert_not_called()
        for info in ({**desired, "Architecture": "amd64"}, {**desired, "RepoDigests": []}):
            with patch.object(bootstrap.shutil, "which", return_value="/bin/docker"), \
                 patch.object(bootstrap, "inspect_dependency", return_value=info), patch.object(bootstrap, "run_checked") as run:
                with self.assertRaises(DevtoolError):
                    bootstrap.prepare_dependencies([], deps)
                run.assert_not_called()

    def test_local_build_uses_dirty_worktree_without_git_version_selection(self):
        source = self.root / "source" / "app"
        source.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(source)], check=True)
        (source / "input").write_text("committed")
        subprocess.run(["git", "-C", str(source), "add", "input"], check=True)
        subprocess.run(["git", "-C", str(source), "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture"], check=True)
        subprocess.run(["git", "-C", str(source), "remote", "add", "origin", "file:///does-not-exist"], check=True)
        (source / "input").write_text("local uncommitted edit")
        self.config.write_bytes(encode_document({"tasks": {"app": {"source": {"url": "file:///does-not-exist"},
            "build_commands": [["cp", "source/app/input", "result.txt"]]}}}))
        with patch.dict(os.environ, {"GIT_ALLOW_PROTOCOL": "file"}):
            rc, out, err = self.call("build", "app")
        self.assertEqual(rc, 0, err)
        self.assertEqual((self.root / "result.txt").read_text(), "local uncommitted edit")
        self.assertIn(" M input", subprocess.check_output(["git", "-C", str(source), "status", "--short"], text=True))
