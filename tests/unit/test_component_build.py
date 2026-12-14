"""Generic component project, fixed inputs and invocation isolation."""
import json
import os
import subprocess
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from devtool_core.config import read_project
from devtool_core.execution import components
from devtool_core.execution.component_build import layer_digest, read_target
from devtool_core.execution.source_lock import restore
from devtool_core.model import DevtoolError
from devtool_core.planning.components import build_plan
from devtool_core.planning.planner import make_plan
from devtool_core.runtime.output import prepare_output
from devtool_core.artifacts.snapshot import observe


EXAMPLE = (Path(__file__).resolve().parents[2] / "examples/component.toml").read_text()


class ComponentBuild(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"DEVTOOL_OUTPUT_ROOT": str(self.root / "output"),
                                                  "DEVTOOL_OUTPUT_PROJECT_ROOT": str(self.root)}))
        self.config = self.root / "sample.toml"
        self.config.write_text(EXAMPLE)
        self.src = self.root / "source/web"
        self.src.mkdir(parents=True)
        def git(*args):
            subprocess.run(["git", "-C", self.src, *args], check=True, capture_output=True)
        git("init", "-b", "main")
        git("remote", "add", "origin", "https://example.invalid/server.git")
        (self.src / "main").write_text("v1")
        git("add", "main")
        git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-m", "one")

    def plan(self, build_id="release-a", target="build.web"):
        return make_plan(read_project(self.config, root=self.root), target, {"build_id": build_id})

    def test_automatic_target_and_parent_approval(self):
        output = prepare_output(self.root)
        self.config.write_text(EXAMPLE.replace("[tasks.web.image]", '[tasks.web.image]\nruntime_only = ["packaging"]'))
        (self.src / "Makefile").write_text("build:")
        (self.src / "packaging").mkdir()
        script = self.src / "packaging/start"
        script.write_text("one")
        project = read_project(self.config, root=self.root)

        def start(name, image_only):
            plan = build_plan(project, "server", {"build_id": name}, image_only=image_only)
            work = self.root / name / "work"
            work.mkdir(parents=True)
            components.begin(output, plan.components, work)
            return plan.components, work

        def compile(job, work, component, build, export, argv, revision):
            (export / "result").mkdir()
            (export / "result/file").write_text("binary")
            return component["builder_image"]

        job, work = start("a", False)
        with self.assertRaisesRegex(DevtoolError, "full build"):
            components.previous(job, output)
        with patch("devtool_core.execution.component_build.run_builder", compile):
            components.execute(job, "build.web", ("make", "build"), work)
        receipt = output / "state/firmware/a/attempt.json"
        receipt.write_text(json.dumps(dict(json.loads(receipt.read_text()), state="SEALED", scope="complete")))
        script.write_text("two")
        job, work = start("b", True)
        self.assertEqual(components.previous(job, output)["release_id"], "a")
        target = components.target_path(job, output, "server")
        self.assertEqual(target, output / "target/a/server")
        fields = job["components"]["server"]
        builder = dict(Id=fields["builder_image"], Architecture="amd64")
        with patch("devtool_core.execution.component_build.inspect", return_value=builder):
            components.inputs(job, work, ["web"])
            with patch("subprocess.run"):
                _, record = components.image(job, work, target, "server", layer_digest(work / "inputs/web/tree", fields["image_inputs"]))
            self.assertNotEqual(record["sources"], record["build_sources"])
            (self.src / "main").write_text("v2")
            job, work = start("c", True)
            with self.assertRaisesRegex(DevtoolError, "build inputs differ"):
                components.image(job, work, target, "server", "")
        path = target / ".devtool-target.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), slot="other")))
        with self.assertRaisesRegex(DevtoolError, "receipt differs"):
            components.target_path(job, output, "server")
        failed, work = start("d", False)
        components.fail(output, failed, work.parent)
        job, _ = start("e", True)
        with self.assertRaisesRegex(DevtoolError, "incomplete"):
            components.target_path(job, output, "server")

    def test_public_plan_uses_project_command(self):
        p = self.plan(target="build.all")
        self.assertEqual(p.tasks, ("build.web", "build.image", "build.all"))
        self.assertEqual(p.steps[0].argv, ("make", "build"))
        self.assertEqual(p.components["components"]["server"]["build_dir"], "build/sample/server")
        self.assertFalse((self.root / "output").exists())

    def test_only_component_builds_share_the_project_lock(self):
        from devtool_core.execution.runner import _component_build_only
        from devtool_core.execution.state import StateStore
        build = self.plan(target="build.web")
        self.assertTrue(_component_build_only(build))
        self.assertFalse(_component_build_only(self.plan(target="build.image")))
        self.assertFalse(_component_build_only(self.plan(target="reimage")))
        store = StateStore(self.root / "state")
        with store.acquire(["project", "custom"], shared_project=True):
            with store.acquire(build.resources, shared_project=True):
                with self.assertRaisesRegex(DevtoolError, "locked: project"):
                    with store.acquire(["project"]):
                        self.fail("writer entered during build")
            with self.assertRaisesRegex(DevtoolError, "locked: custom"):
                with store.acquire(["custom"], shared_project=True):
                    self.fail("explicit resource lost exclusivity")
        with store.acquire(["project"]):
            with self.assertRaisesRegex(DevtoolError, "locked: project"):
                with store.acquire(build.resources, shared_project=True):
                    self.fail("build entered during write")

    def test_preflight_checks_host_tools_and_internal_actions(self):
        from devtool_core.execution.preflight import inspect_plan
        plan = self.plan(target="build.all")
        with patch("shutil.which", side_effect=lambda cmd, **kw: cmd if cmd in ("docker", "git") else None):
            build, seal = inspect_plan(plan)
            self.assertTrue(build["command_available"] and seal["command_available"])
            self.assertEqual(build["missing_tools"], [])
            self.assertEqual(seal["missing_tools"], ["make"])
        with patch("shutil.which", return_value=None):
            build, seal = inspect_plan(plan)
            self.assertEqual(build["missing_tools"], ["docker", "git"])
        self.assertFalse((self.root / "output").exists())

    def test_invalid_members_and_paths(self):
        for old, new in [('task = "web"', 'task = "unknown"'), ("target/{{build_id}}", "target/current"),
                         ("build/{{config_key}}", "build/../other"), ("linux/amd64", "linux/bad"),
                         ('name = "example"', 'name = "demo"\nverifier = "other"')]:
            with self.subTest(new=new), self.assertRaises(DevtoolError):
                self.config.write_text(EXAMPLE.replace(old, new))
                self.plan()

    def test_frozen_image_inputs(self):
        paths = self.plan().components["components"]["server"]["image_inputs"]
        recipe = self.src / "Makefile"
        recipe.write_text("build:")
        with self.assertRaises(DevtoolError):
            layer_digest(self.src, paths)
        folder = self.src / "packaging"
        folder.mkdir()
        entry = folder / "run"
        entry.write_text("start")
        before = layer_digest(self.src, paths)
        (self.src / "main").write_text("v2")
        self.assertEqual(layer_digest(self.src, paths), before)
        entry.chmod(0o755)
        self.assertNotEqual(layer_digest(self.src, paths), before)
        entry.write_bytes(b"\x7fELF")
        with self.assertRaises(DevtoolError):
            layer_digest(self.src, paths)
        entry.unlink()
        entry.symlink_to("../main")
        with self.assertRaises(DevtoolError):
            layer_digest(self.src, paths)
        for decl in ('runtime_dir = "other"', 'inputs = ["../escape"]', 'inputs = ["a", "a/b"]',
                     'inputs = []', 'runtime_sha256 = "' + "a" * 64 + '"'):
            self.config.write_text(EXAMPLE.replace('inputs = ["Makefile", "packaging"]', decl))
            with self.assertRaises(DevtoolError):
                self.plan()

    def test_incremental_directory_is_owned_by_the_component(self):
        output = prepare_output(self.root)
        calls = []
        def compile(job, work, component, build, export, argv, revision):
            calls.append(build)
            (build / "counter").write_text(str(len(calls)))
            (export / "result").mkdir()
            (export / "result/file").write_text((build / "counter").read_text())
            return component["builder_image"]
        for ident in ("a", "b"):
            p = self.plan(ident)
            work = self.root / ident / "work"
            work.mkdir(parents=True)
            components.begin(output, p.components, work)
            with patch("devtool_core.execution.component_build.run_builder", compile):
                components.execute(p.components, p.steps[0].task, p.steps[0].argv, work)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        self.assertEqual((output / "target/a/server/file").read_text(), "1")
        second = output / "target/b/server"
        self.assertEqual((second / "file").read_text(), "2")
        (second / "file").write_text("unexpected mutation")
        with self.assertRaises(DevtoolError):
            read_target(second, p.components["components"]["server"], p.components, "server")
        with self.assertRaises(FileExistsError):
            components.begin(output, p.components, work)

    def test_a_failed_full_build_is_never_a_candidate(self):
        p = self.plan(target="build.all")
        output = prepare_output(self.root)
        components.begin(output, p.components, self.root / "work")
        components.fail(output, p.components, self.root)
        receipt = output / "state/firmware/release-a/attempt.json"
        self.assertEqual(components.checked(receipt)["state"], "FAILED")
        with self.assertRaises(DevtoolError):
            components.candidate(p.components, output)

    def test_source_permissions_are_reproducible_across_checkouts(self):
        sources = self.plan().components["sources"]
        main = self.src / "main"
        main.chmod(0o600)
        snap = self.root / "snapshot"
        initial = observe(self.root, "web", sources["web"], snap)
        self.assertEqual((snap / "main").stat().st_mode & 0o777, 0o644)
        self.assertEqual(main.stat().st_mode & 0o777, 0o600)
        main.chmod(0o664)
        self.assertEqual(initial, observe(self.root, "web", sources["web"]))
        other = self.root / "other"
        other.mkdir()
        restore(other, self.root, sources, {"web": initial})
        main.chmod(0o755)
        self.assertNotEqual(initial["sha256"], observe(self.root, "web", sources["web"])["sha256"])

    def test_working_copy_and_source_restore(self):
        sources = self.plan().components["sources"]
        initial = observe(self.root, "web", sources["web"])
        other = self.root / "clone"
        other.mkdir()
        restore(other, self.root, sources, {"web": initial})
        self.assertEqual(initial, observe(other, "web", sources["web"]))
        with self.assertRaises(DevtoolError):
            restore(other, self.root, sources, {"web": initial})
        (self.src / "main").unlink()
        (self.src / "new").write_text("local")
        snap = self.root / "snapshot"
        modified = observe(self.root, "web", sources["web"], snap)
        self.assertNotEqual(initial["sha256"], modified["sha256"])
        self.assertTrue(modified["dirty"])
        self.assertFalse((snap / "main").exists())
        self.assertEqual((snap / "new").read_text(), "local")
        (self.src / "escape").symlink_to(self.root)
        with self.assertRaises(DevtoolError):
            observe(self.root, "web", sources["web"])
