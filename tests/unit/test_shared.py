import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from devtool_core.config.device import decode
from devtool_core.config.loader import load
from devtool_core.cli import shared
from devtool_core.model import DevtoolError
from .test_selection import Workspace

IMAGE = "sha256:" + "3" * 64


class SharedService(Workspace):
    def setUp(self):
        super().setUp()
        self.profile = self.root / "configs/deploy/deploy-baseline.toml"
        with self.profile.open("a") as baseline:
            baseline.write("""
[shared.helper.hosts]
"user@example.invalid" = "demo"
[shared.helper.base.deployment]
project = "helper"
root = "/var/tmp/helper"
runtime_profile = "helper"
ensure_image = true
[shared.helper.base.tasks.all]
dependencies = ["helper"]
[shared.helper.base.tasks.helper.services.worker]
image = "worker"
command = "exec worker"
[shared.helper.base.tasks.helper.services.worker.container]
container_name = "sample-worker"
network_mode = "none"
[shared.helper.variants.demo.tasks.helper.services.worker.container]
user = "123:456"
""")
        lab = self.profile.with_name("lab.toml")
        lab.write_text(lab.read_text().replace("[deployment]", '[deployment]\nshared = "helper"\nverify_exports = true')
                       .replace("[device]", '[device]\narchitecture = "arm64"'))
        config = load(self.root, lab)
        self.decoded = shared.shared_config(config, decode(config.data))
        (self.project / "image").mkdir(parents=True)

    def deploy(self, *args, code=0):
        return self.cli("deploy", *args, "-b", "demo", "-d", "lab", "--dry-run", code=code)

    def test_baseline_binding(self):
        deployment = shared.plan(self.decoded, "install")
        self.assertEqual(deployment.document["services"]["worker"]["user"], "123:456")
        self.assertEqual(deployment.device["host"], "user@example.invalid")
        self.assertEqual(json.loads(self.deploy("install", "helper"))["config"], "lab")
        self.cli("deploy", "ps", "-d", "helper", "--dry-run", code=2)

    def test_duplicate_override(self):
        with self.profile.open("a") as file:
            file.write('container_name = "other"\n')
        self.assertIn("duplicate field", self.deploy("update", code=2))

    def test_scope(self):
        for action in ("update", "install"):
            self.assertEqual(json.loads(self.deploy(action))["ensure_image"]["project"], "helper")
            self.assertNotIn("ensure_image", json.loads(self.deploy(action, "example")))
            self.assertEqual(json.loads(self.deploy(action, "helper"))["services"], ["worker"])
        for action in ("restart", "clean", "stop"):
            self.assertNotIn("ensure_image", json.loads(self.cli("deploy", action, "-d", "lab", "--dry-run")))
            self.cli("deploy", action, "helper", "-d", "lab", "--dry-run", code=2)

    def test_wrong_host(self):
        self.profile.write_text(self.profile.read_text().replace("example.invalid", "other.invalid"))
        self.assertIn("shared host variant", self.deploy("install", code=2))

    def reconcile(self, old, expected, result=IMAGE, denied=False):
        previous = ("a"*64, "exited") if old else (None, "missing")
        with (patch.object(shared, "transport"), patch.object(shared, "verify_selection", return_value={"worker":IMAGE}),
              patch.object(shared, "current", side_effect=[(previous, old), (("b"*64,"running"),result)]),
              patch.object(shared, "guard_direct", side_effect=DevtoolError("approval") if denied else None),
              patch.object(shared, "operate", return_value=0) as operate):
            try:
                self.assertEqual(shared.ensure(self.decoded, self.project/"image"), 0)
            finally:
                if expected:
                    self.assertEqual(operate.call_args.args[2], expected)
                    self.assertEqual(operate.call_args.kwargs["expected_snapshot"], previous)
                else:
                    operate.assert_not_called()

    def test_reconcile(self):
        self.reconcile(None, "install")
        self.reconcile(IMAGE, None)
        self.reconcile("old", "update")
        with self.assertRaisesRegex(DevtoolError, "does not match"):
            self.reconcile("old", "update", result="old")
        with self.assertRaisesRegex(DevtoolError, "approval"):
            self.reconcile("old", None, denied=True)

    def test_inspection(self):
        deployment = shared.plan(self.decoded, "install")
        run = MagicMock()
        snapshot = ("a"*64, "running")
        run.return_value = SimpleNamespace(returncode=0, stdout=IMAGE)
        with patch.object(shared, "inspect", return_value=(0, snapshot)) as inspect:
            self.assertEqual(shared.current(run, deployment), (snapshot, IMAGE))
            inspect.side_effect = [(0, snapshot), (0, (None,"missing"))]
            with self.assertRaisesRegex(DevtoolError, "changed"):
                shared.current(run, deployment)
        run.return_value = SimpleNamespace(returncode=0, stdout=json.dumps("a"*64)+' "/sample-worker" "running" {}')
        with self.assertRaisesRegex(DevtoolError, "部署实例"):
            shared.current(run, deployment)

    def test_whole_project_stops_on_shared_failure(self):
        with (patch("devtool_core.cli.managed.route", return_value=None),
              patch("devtool_core.cli.managed.guard_direct"),
              patch("devtool_core.artifacts.docker.verify_selection"),
              patch("devtool_core.cli.managed.transport"),
              patch("devtool_core.cli.managed.ensure", return_value=7) as ensure,
              patch("devtool_core.cli.managed.operate") as operate):
            self.cli("deploy", "update", "-b", "demo", "-d", "lab", code=7)
            ensure.assert_called_once()
            operate.assert_not_called()

    def test_approval_stays_scoped(self):
        with (patch("devtool_core.cli.managed.route", return_value=0) as route,
              patch("devtool_core.cli.managed.ensure") as ensure):
            self.cli("deploy", "update", "helper", "-b", "demo", "-d", "lab",
                     "--request", "change", "--approval", "a"*64)
            self.assertEqual(route.call_args.args[1].settings["project"], "helper")
            ensure.assert_not_called()

    def test_explicit_start_checks_helper(self):
        preview = json.loads(self.cli("deploy", "start", "helper", "-d", "lab", "--dry-run"))
        self.assertEqual(preview["services"], ["worker"])
        with (patch("devtool_core.cli.managed.route", return_value=None),
              patch("devtool_core.cli.managed.transport"),
              patch("devtool_core.cli.managed.guard_direct"),
              patch("devtool_core.cli.managed.current", return_value=((None, "missing"), None)),
              patch("devtool_core.cli.managed.DockerExecutor.run") as start):
            self.assertIn("not installed", self.cli("deploy", "start", "helper", "-d", "lab", code=2))
            start.assert_not_called()

    def test_reuse_session(self):
        run = MagicMock()
        with (patch.object(shared, "transport") as transport,
              patch.object(shared, "verify_selection", return_value={"worker":IMAGE}),
              patch.object(shared, "current", return_value=(("a"*64, "running"),IMAGE)) as current):
            self.assertEqual(shared.ensure(self.decoded, self.project/"image", connection=run), 0)
            self.assertIs(current.call_args.args[0], run)
            transport.assert_not_called()

    def test_bind_install_only_selected_provider_once(self):
        helper = shared.plan(self.decoded, "install")
        helper.document["volumes"] = {"cfg":{"driver_opts":{"device":"/data/conf","o":"bind,ro"}}}
        parent = shared.plan(self.decoded, "install")
        parent.settings["data_root"] = "/data"
        parent.file_tasks = {"cfg":{"provides":["conf/"]},"other":{"provides":["other/"]}}
        run = MagicMock(side_effect=[SimpleNamespace(returncode=n) for n in (1,0)])
        with (patch.object(shared, "operate", return_value=0) as operate,
              patch.object(shared, "inspect", return_value=(0,(None,"missing"))),
              patch.object(shared, "guard_direct")):
            self.assertEqual(shared.prepare_binds(run, helper, parent, self.project/"image"),0)
            selected = operate.call_args.args[1]
            self.assertEqual(list(selected.file_tasks),["cfg"])
            self.assertFalse(selected.services)
            self.assertEqual(list(parent.file_tasks),["other"])

    def test_missing_bind_prevents_replacement(self):
        with (patch.object(shared, "transport"), patch.object(shared, "verify_selection", return_value={"worker":IMAGE}),
              patch.object(shared, "current", return_value=(("a"*64,"running"),"old")),
              patch.object(shared, "missing_binds", return_value={"/unavailable"}),
              patch.object(shared, "guard_direct"),patch.object(shared, "operate") as operate):
            with self.assertRaisesRegex(DevtoolError,"missing shared bind"):
                shared.ensure(self.decoded, self.project/"image")
            operate.assert_not_called()
