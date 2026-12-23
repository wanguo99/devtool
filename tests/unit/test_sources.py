import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from .test_selection import Workspace


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True, stderr=subprocess.PIPE).strip()


def commit(root, data):
    (root / "data").write_text(data)
    git(root, "add", ".")
    git(root, "commit", "-m", data)
    return git(root, "rev-parse", "HEAD")


class Sources(Workspace):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {"GIT_ALLOW_PROTOCOL": "file", "GIT_AUTHOR_NAME": "test",
                                    "GIT_COMMITTER_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                                    "GIT_COMMITTER_EMAIL": "test@example.invalid", "GIT_CONFIG_GLOBAL": "/dev/null"})
        env.start()
        self.addCleanup(env.stop)
        child = None
        for name in ("nested", "child", "parent"):
            root = self.root / name
            git(self.root, "init", "-b", "main", name)
            if child:
                git(root, "submodule", "add", str(child), "sub dir")
            commit(root, "first")
            child = root
        self.parent = root
        self.path = self.root / "source/demo"
        self.sub = self.path / "sub dir"
        self.build.write_text(f"""include="build-baseline.toml"
[tasks.demo.source]
url="{root}"
branch="main"
submodules=true
""")
        self.cli("config", "set", "--build-profile", "demo")
        self.cli("source", "download")

    def test_single_branch_history_and_tracking(self):
        git(self.parent, "branch", "unused")
        git(self.parent, "switch", "-c", "topic/one")
        tip = commit(self.parent, "topic")
        self.cli("source", "remove", "demo")
        self.build.write_text(self.build.read_text().replace(str(self.parent), self.parent.as_uri())
                              .replace('branch="main"', 'branch="topic/one"'))
        self.cli("source", "download")
        self.assertEqual(git(self.path, "rev-parse", "HEAD"), tip)
        self.assertEqual(git(self.path, "rev-list", "--count", "HEAD"), "2")
        self.assertEqual(git(self.path, "rev-parse", "--is-shallow-repository"), "false")
        self.assertEqual(git(self.path, "branch", "--format=%(refname:short)"), "topic/one")
        self.assertFalse(git(self.path, "branch", "-r", "--list", "origin/main", "origin/unused"))
        self.assertEqual(git(self.path, "config", "--get-all", "remote.origin.fetch"),
                         "+refs/heads/topic/one:refs/remotes/origin/topic/one")

    def test_tag_cannot_replace_a_branch(self):
        git(self.parent, "tag", "tag-only")
        self.cli("source", "remove", "demo")
        self.build.write_text(self.build.read_text().replace('branch="main"', 'branch="tag-only"'))
        self.cli("source", "download", code=2)
        self.assertFalse(self.path.exists())

    def test_existing_wildcard_checkout(self):
        git(self.path, "remote", "set-branches", "origin", "*")
        git(self.parent, "branch", "feature")
        self.build.write_text(self.build.read_text().replace('branch="main"', 'branch="feature"'))
        self.cli("source", "update")
        self.assertEqual(git(self.path, "config", "--get-all", "remote.origin.fetch"),
                         "+refs/heads/*:refs/remotes/origin/*")
        self.assertEqual(git(self.path, "rev-parse", "--abbrev-ref", "@{u}"), "origin/feature")

    def test_shared_checkout(self):
        git(self.parent, "switch", "-c", "feature")
        new = commit(self.root / "child", "second")
        git(self.parent / "sub dir", "pull", "--ff-only")
        first = commit(self.parent, "feature")
        self.build.write_text(self.build.read_text().replace('branch="main"', 'branch="feature"'))
        self.cli("source", "download")
        self.assertEqual(git(self.path, "branch", "--show-current"), "feature")
        self.assertEqual(git(self.sub, "rev-parse", "HEAD"), new)
        self.assertEqual(git(self.path, "rev-parse", "--abbrev-ref", "@{u}"), "origin/feature")
        git(self.parent, "branch", "unused")
        latest = commit(self.parent, "latest")
        git(self.path, "fetch", "origin")
        self.assertEqual(git(self.path, "rev-parse", "@{u}"), latest)
        self.assertFalse(git(self.path, "branch", "-r", "--list", "origin/unused"))
        git(self.path, "switch", "main")
        git(self.path, "submodule", "update")
        self.cli("source", "download")
        self.assertEqual(git(self.path, "rev-parse", "HEAD"), first)
        git(self.path, "switch", "main")
        git(self.path, "submodule", "update")
        self.cli("source", "update")
        self.assertEqual(git(self.path, "rev-parse", "HEAD"), latest)
        self.assertEqual(git(self.sub, "rev-parse", "HEAD"), new)

    def test_update_new_branch_and_missing_remote(self):
        self.build.write_text(self.build.read_text().replace('branch="main"', 'branch="feature"'))
        for action in ("download", "update"):
            self.cli("source", action, code=2)
            self.assertEqual(git(self.path, "branch", "--show-current"), "main")
        self.assertEqual(git(self.path, "config", "--get-all", "remote.origin.fetch"),
                         "+refs/heads/main:refs/remotes/origin/main")
        git(self.parent, "switch", "-c", "feature")
        latest = commit(self.parent, "latest")
        self.cli("source", "update")
        self.assertEqual(git(self.path, "branch", "--show-current"), "feature")
        self.assertEqual(git(self.path, "rev-parse", "HEAD"), latest)

    def test_switch_protects_checkout(self):
        git(self.parent, "branch", "feature")
        self.build.write_text(self.build.read_text().replace('branch="main"', 'branch="feature"'))
        self.cli("source", "remove", "demo", code=2)
        for file in (self.path / "data", self.sub / "data", self.path / "untracked"):
            file.write_text("editing")
            for action in ("download", "update"):
                self.cli("source", action, code=2)
                self.assertEqual(git(self.path, "branch", "--show-current"), "main")
                self.assertEqual(file.read_text(), "editing")
            if file.name == "untracked":
                file.unlink()
            else:
                git(file.parent, "restore", "data")
        git(self.path, "remote", "set-url", "origin", str(self.root / "child"))
        self.cli("source", "download", code=2)
        self.assertEqual(git(self.path, "branch", "--show-current"), "main")

    def test_direct_only_and_ff(self):
        self.assertTrue((self.sub / "data").exists())
        self.assertFalse((self.sub / "sub dir/data").exists())
        git(self.path, "submodule", "deinit", "-f", "--", "sub dir")
        self.cli("source", "download")
        old = git(self.sub, "rev-parse", "HEAD")
        new = commit(self.root / "child", "second")
        git(self.parent / "sub dir", "pull", "--ff-only")
        commit(self.parent, "change")
        self.cli("source", "update")
        self.assertEqual(git(self.sub, "rev-parse", "HEAD"), new)
        git(self.sub, "checkout", old)
        self.cli("source", "download")
        self.cli("source", "update", code=2)
        self.cli("source", "remove", "demo", code=2)
        self.assertEqual(git(self.sub, "rev-parse", "HEAD"), old)
        git(self.sub, "checkout", new)
        self.cli("source", "remove", "demo")
        self.assertFalse(self.path.exists())

    def test_protected_work(self):
        for path in [self.path, self.sub]:
            (path / "data").write_text("editing")
            self.cli("source", "download")
            self.cli("source", "update", code=2)
            self.cli("source", "remove", "demo", code=2)
            self.assertEqual((path / "data").read_text(), "editing")
            git(path, "restore", "data")
        for path in [self.sub, self.path]:
            git(path, "checkout", "-b", "private")
            commit(path, "local")
            git(path, "checkout", "main")
            self.cli("source", "remove", "demo", code=2)
            self.assertTrue(path.exists())
            git(path, "branch", "-D", "private")


class Images(Workspace):
    @patch("devtool_core.sources.groups.subprocess.run")
    def test_pinned(self, run):
        ref = "example.invalid/test@sha256:" + "a" * 64
        self.build.write_text(f"""include="build-baseline.toml"
[tasks.tool.source]
url="{ref}"
type="docker"
platform="linux/arm64"
default=false
""")
        self.cli("config", "set", "--build-profile", "demo")
        self.cli("source", "download")
        run.assert_not_called()
        run.return_value.returncode = 0
        data = {"Os": "linux", "Architecture": "arm64", "RepoDigests": [ref]}
        run.return_value.stdout = json.dumps([data])
        self.cli("source", "download", "tool")
        self.assertEqual(run.call_count, 1)
        for change in [{"Architecture": "amd64"}, {"RepoDigests": []}]:
            run.return_value.stdout = json.dumps([data | change])
            self.cli("source", "download", "tool", code=2)
            self.assertEqual(run.call_args_list[-2].args[0], ["docker", "pull", "--platform", "linux/arm64", ref])
