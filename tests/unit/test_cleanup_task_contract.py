"""Project-owned cleanup needs no native lifecycle dispatcher or Docker policy."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.profile import encode_document
from devtool_core.cli import main


class CleanupTaskContract(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        self.root.mkdir()
        self.profiles = self.root / "configs"
        self.profiles.mkdir()
        self.state = Path(temp.name) / "state"
        env = patch.dict(os.environ, {"DEVTOOL_STATE_HOME": str(self.state)})
        env.start()
        self.addCleanup(env.stop)
        for name in ("alpha", "beta"):
            config = {
                "prefixes": {"workdir": "/srv", "image": name, "container": name},
                "parameters": {"host": {"default": "user@example.invalid"},
                               "workdir": {"default": ""}},
                "options": {"host": "host", "workdir": "workdir"},
                "targets": {"lab": {"kind": "ssh", "host": "{{host}}", "workdir": "{{workdir}}"}},
                "tasks": {task: {"commands": [["echo", name, task]], "forward_args": True,
                                 "target": "lab"}
                          for task in ("clean.containers", "clean.images", "clean.artifacts",
                                       "clean.cache", "clean.workdir", "purge", "start")},
                "transfer_history": {"enabled": True, "path": ".cache/transfers.jsonl"},
            }
            (self.profiles / (name + ".toml")).write_bytes(encode_document(config))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--project", str(self.root), "config", "--profile", "configs/alpha.toml"]), 0)

    def call(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--project", str(self.root), *args])
        self.assertEqual(code, 0, err.getvalue())
        return json.loads(out.getvalue())

    def test_cleanup_selection_and_opaque_business_options(self):
        for profile in ("alpha", "beta"):
            selection = ("--profile", "configs/beta.toml") if profile == "beta" else ()
            for task in ("clean.containers", "clean.images", "clean.artifacts", "clean.cache", "purge", "start"):
                for flags in ((), ("--tag", "default"), ("--tag", "trial"),
                              ("--tag", "a b; literal", "--apply", "--confirm-data-loss")):
                    with self.subTest(profile=profile, task=task, flags=flags):
                        result = self.call("plan", *task.split("."), *selection, "--host", "user@example.invalid", *flags)
                        self.assertEqual(result["config"], str(self.profiles / (profile + ".toml")))
                        self.assertEqual(len(result["steps"]), 1)
                        step = result["steps"][0]
                        self.assertEqual(step["argv"][0], "ssh")
                        remote = shlex.split(step["argv"][-1])
                        self.assertTrue(remote[1].startswith("/srv/devtool-workdir/"))
                        self.assertEqual(remote[remote.index("echo"):], ["echo", profile, task, *flags])
                        self.assertNotIn("prepare-remote", step["argv"])
        self.assertEqual((self.root / "output/.profile.toml").readlink(), Path("../configs/alpha.toml"))
        self.assertFalse(self.state.exists())
        self.assertFalse((self.root / ".cache").exists())

    def test_explicit_path_and_no_side_effects_for_plan_and_dry_run(self):
        for args in (("plan", "clean", "workdir"), ("clean", "workdir", "--dry-run")):
            plan = self.call(*args, "--host", "another@example.invalid",
                             "--workdir", "/srv/existing workspace", "--apply")
            self.assertEqual(len(plan["steps"]), 1)
            argv = plan["steps"][0]["argv"]
            self.assertEqual(argv[-2], "another@example.invalid")
            remote = shlex.split(argv[-1])
            self.assertEqual(remote[1], "/srv/existing workspace")
            self.assertEqual(remote[remote.index("echo"):], ["echo", "alpha", "clean.workdir", "--apply"])
        self.assertFalse(self.state.exists())
        self.assertFalse((self.root / ".cache").exists())
