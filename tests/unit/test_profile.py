"""Project TOML inheritance and prepared-workspace round trips."""

from pathlib import Path
import tempfile
import unittest

from devtool_core.config import read_project
from devtool_core.delivery.bootstrap import bundle, decode_bundle, digest
from devtool_core.model import DevtoolError
from devtool_core import __version__
from devtool_core.planning.planner import make_plan
from devtool_core.profile import profile_digest, read_profile


class Profiles(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.base = self.root / "base.toml"
        self.base.write_text(
            '[tasks.a]\nbuild_commands = [["echo", "base"]]\n'
            '[tasks.a.source]\nurl = "https://example.invalid/a.git"\nbranch = "main"\n'
            '[tasks.b]\nbuild_commands = [["echo", "b"]]\n'
        )
        self.selected = self.root / "configs/variant.toml"
        self.selected.parent.mkdir()
        self.selected.write_text(
            'include = "../base.toml"\n[tasks.a]\nbuild_commands = [["echo", "variant"]]\n'
            '[tasks.a.source]\nbranch = "variant"\n[tasks.c]\nbuild_commands = [["echo", "c"]]\n'
        )

    def test_overlay_keeps_source_and_execution_order(self):
        profile = read_profile(self.selected, root=self.root)
        self.assertEqual(list(profile.document["tasks"]), ["a", "b", "c"])
        self.assertEqual(profile.document["tasks"]["a"]["source"],
                         {"url": "https://example.invalid/a.git", "branch": "variant"})
        self.assertEqual(profile.document["tasks"]["a"]["build_commands"], [["echo", "variant"]])
        self.assertEqual(read_project(self.selected, root=self.root).tasks["build.all"].dependencies,
                         ("build.a", "build.b", "build.c"))

    def test_sources_resolve_once_after_the_last_overlay(self):
        self.base.write_text(
            '[tasks.tools.consumer]\nsource_dependencies = ["producer"]\n'
            'source_test_commands = [["python3", "-B", "{{source.path}}/test.py"]]\n'
            '[tasks.tools.consumer.source]\nref = "producer"\n'
            '[tasks.producer]\nsource_test_commands = [["{{source.path}}/check", "--dir={{source.path}}"]]\n'
            '[tasks.producer.source]\nurl = "https://example.invalid/project"\n'
        )
        self.selected.write_text('include = "../base.toml"\n[tasks.producer.source]\npath = "src/variant path"\n')
        self.assertEqual(read_profile(self.base).document["tasks"]["tools"]["consumer"]["source"],
                         {"path": "source/producer"})
        profile = read_profile(self.selected, root=self.root)
        tasks = profile.document["tasks"]
        self.assertEqual(tasks["tools"]["consumer"]["source"], {"path": "src/variant path"})
        self.assertEqual(tasks["producer"]["test_commands"], [["src/variant path/check", "--dir=src/variant path"]])
        self.assertEqual(tasks["tools"]["consumer"]["test_commands"],
                         [["python3", "-B", "src/variant path/test.py"]])
        project = read_project(self.selected, root=self.root)
        self.assertEqual(project.tasks["download.consumer"].dependencies, ("source.download.producer",))
        snapshot = self.root / "effective.toml"
        snapshot.write_bytes(project.effective_config)
        self.assertEqual(read_profile(snapshot).document, profile.document)
        self.assertEqual(profile_digest(read_profile(snapshot).document), profile_digest(profile.document))

    def test_source_binding_diagnostics(self):
        self.base.write_text(
            '[tasks.lib.source]\nurl = "https://example.invalid/lib"\n'
            '[tasks.component]\nsource_dependencies = ["lib"]\n'
            'source_test_commands = [["python3", "{{source.path}}/test.py"]]\n'
            '[tasks.component.source]\nref = "lib"\n'
        )
        cases = [
            ('[tasks.component.source]\nref = "missing"', "one enabled Git source"),
            ('[tasks.lib]\nstatus = "disabled"', "one enabled Git source"),
            ('[tasks.lib.source]\ntype = "docker"', "one enabled Git source"),
            ('[tasks.other.lib.source]\nurl = "https://example.invalid/lib2"', "found 2"),
            ('[tasks.component.source]\npath = "wrong"', "expected 'source/lib'.*got 'wrong'"),
            ('[tasks.component.source]\nurl = "https://example.invalid/b"', "another source"),
            ('[tasks.component]\nsource_dependencies = []', "source_dependencies"),
            ('[tasks.component]\ntest_commands = [["python3", "wrong/test.py"]]', "test_commands conflicts"),
            ('[tasks.component]\nsource_test_commands = [["echo", "wrong"]]', "must reference"),
            ('[tasks.component]\nsource_test_commands = [["{{source.path}}/../other/test"]]', "cannot traverse"),
            ('[tasks.component]\nsource_test_commands = []', "nonempty"),
        ]
        for override, message in cases:
            self.selected.write_text('include = "../base.toml"\n' + override + '\n')
            with self.subTest(override=override), self.assertRaisesRegex(DevtoolError, "variant.toml: tasks.component.*" + message):
                read_project(self.selected, root=self.root)

    def test_disabled_implicit_source_and_ordinary_tests(self):
        self.base.write_text(
            '[tasks.a]\nstatus = "disabled"\nsource_test_commands = [["ignored"]]\n'
            '[tasks.a.source]\nref = "missing"\n'
            '[tasks.b]\ntest_commands = [["echo", "ordinary"]]\n'
            '[tasks.b.source]\npath = "src/local"\n'
        )
        self.assertEqual(read_project(self.base).tasks["test.b"].commands, (("echo", "ordinary"),))

    def test_command_parts_overlay_and_engine_version(self):
        self.base.write_text("""
[command_parts]
common = ["--version", "{{engine}}"]
extra = []
[parameters.engine]
derive = "engine_version"
[tasks.lib]
build_commands = [["make", {part="common"}, {part="extra"}]]
[commands]
check = ["echo", {part="extra"}]
""")
        self.selected.write_text('include = "../base.toml"\n[command_parts]\nextra = ["MODE=with space"]\n')
        project = read_project(self.selected, root=self.root)
        plan = make_plan(project, "build.lib")
        self.assertEqual(plan.steps[0].argv, ("make", "--version", __version__, "MODE=with space"))
        self.assertEqual(make_plan(project, "check").steps[0].argv, ("echo", "MODE=with space"))
        self.assertEqual(make_plan(read_project(self.base), "check").steps[0].argv, ("echo",))
        with self.assertRaisesRegex(DevtoolError, "cannot override"):
            make_plan(project, "build.lib", {"engine": "0.0.0"})
        self.base.write_text(self.base.read_text().replace('part="common"', 'part="missing"'))
        with self.assertRaisesRegex(DevtoolError, "unknown command part"):
            read_project(self.base)

    def test_digest_covers_effective_inheritance(self):
        original = profile_digest(read_profile(self.selected, root=self.root).document)
        self.base.write_text("# Comment\n" + self.base.read_text())
        self.assertEqual(profile_digest(read_profile(self.selected, root=self.root).document), original)
        self.base.write_text(self.base.read_text().replace('"echo", "b"', '"echo", "changed"'))
        self.assertNotEqual(profile_digest(read_profile(self.selected, root=self.root).document), original)

    def test_only_selected_layer_must_use_its_command_parts(self):
        common = self.root / "shared.toml"
        common.write_text('[command_parts]\nflags = ["--base"]\nother = ["--other"]\n')
        self.base.write_text('include = "shared.toml"\n[tasks.app]\nbuild_commands = [["make", {part="flags"}]]\n')
        self.selected.write_text('include = "../base.toml"\n[command_parts]\nflags = []\n')
        project = read_project(self.selected, root=self.root)
        self.assertEqual(make_plan(project, "build.app").steps[0].argv, ("make",))
        self.assertEqual(make_plan(read_project(self.base), "build.app").steps[0].argv, ("make", "--base"))
        for name in ("flag", "other"):
            self.selected.write_text(f'include = "../base.toml"\n[command_parts]\n{name} = ["--unused"]\n')
            with self.subTest(name=name), self.assertRaisesRegex(DevtoolError, f"variant.toml.*unused command part '{name}'"):
                read_profile(self.selected, root=self.root)

    def test_command_parts_use_final_commands_and_report_nearby_names(self):
        self.base.write_text('[command_parts]\nflags = []\n[commands]\ncheck = ["echo", {part="flags"}]\n')
        self.selected.write_text('include = "../base.toml"\n[command_parts]\nflags = []\n[commands]\ncheck = ["echo"]\n')
        with self.assertRaisesRegex(DevtoolError, "variant.toml.*unused command part 'flags'"):
            read_profile(self.selected, root=self.root)
        self.base.write_text('[command_parts]\nflags = []\nflag = []\n[commands]\ncheck = ["echo", {part="flags"}]\n')
        with self.assertRaisesRegex(DevtoolError, "base.toml.*unused command part 'flag'.*'flags'"):
            read_profile(self.base)
        self.base.write_text('[commands]\ncheck = ["echo", {part="missing"}]\n')
        with self.assertRaisesRegex(DevtoolError, "base.toml.*unknown command part 'missing'"):
            read_profile(self.base)

    def test_rejects_external_missing_and_circular_includes(self):
        for relative in ("../missing.toml", "../../external.toml", "variant.toml", "/base.toml"):
            with self.subTest(relative=relative), self.assertRaises(DevtoolError):
                self.selected.write_text(f'include = "{relative}"\n')
                read_profile(self.selected, root=self.root)
        self.selected.write_text('include = "../base.toml"\n')
        self.base.write_text('include = "configs/variant.toml"\n')
        with self.assertRaisesRegex(DevtoolError, "circular TOML include"):
            read_profile(self.selected, root=self.root)

    def test_nested_includes_keep_order_and_participate_in_transfer(self):
        common = self.root / "common.toml"
        common.write_text('[tasks.a]\nbuild_commands = [["echo", "common"]]\n')
        self.base.write_text('include = "common.toml"\n' + self.base.read_text())
        profile = read_profile(self.selected, root=self.root)
        self.assertEqual(list(profile.sources), [common, self.base, self.selected])
        remote = self.root / "remote"
        self.assertIn("common.toml", self.transfer(self.selected, remote))
        self.assertEqual(read_profile(remote/"configs/variant.toml").document, profile.document)
        self.assertEqual(list(profile.document["tasks"]), ["a", "b", "c"])

    def transfer(self, selected, remote):
        data = bundle(self.root, selected, ())
        files = decode_bundle(data, digest(data))
        for name, (content, _, _) in files.items():
            destination = remote / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
        return files

    def test_remote_bundle_has_independent_default_and_named_profiles(self):
        remote = self.root / "remote"
        files = self.transfer(self.selected, remote)
        self.assertEqual(set(files), {"devtool.toml", "base.toml", "configs/variant.toml"})
        expected = read_profile(self.selected, root=self.root).document
        self.assertEqual(read_profile(remote / "devtool.toml").document, expected)
        self.assertEqual(read_profile(remote / "configs/variant.toml").document, expected)

    def test_preparing_two_profiles_that_include_the_default(self):
        self.base.rename(self.root / "devtool.toml")
        self.selected.write_text(self.selected.read_text().replace("../base.toml", "../devtool.toml"))
        other = self.selected.with_name("other.toml")
        other.write_text('include = "../devtool.toml"\n[tasks.b]\nbuild_commands = [["echo", "other"]]\n')
        remote = self.root / "remote"
        self.transfer(self.selected, remote)
        self.transfer(other, remote)
        self.assertEqual(read_profile(remote / "configs/variant.toml").document,
                         read_profile(self.selected, root=self.root).document)
        self.assertEqual(read_profile(remote / "devtool.toml").document,
                         read_profile(other, root=self.root).document)

    def test_named_snapshot_supports_local_include_symlink(self):
        (self.root / "alias.toml").symlink_to(self.base.name)
        self.selected.write_text(self.selected.read_text().replace("../base.toml", "../alias.toml"))
        remote = self.root / "remote"
        self.transfer(self.selected, remote)
        self.assertEqual(read_profile(remote / "configs/variant.toml").document,
                         read_profile(self.selected, root=self.root).document)
