"""Persistent remote workdir preparation without any actual SSH target."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.profile import encode_document
from devtool_core.cli import main
from devtool_core.config import read_project
from devtool_core.model import DevtoolError
from devtool_core.runtime import remote_workspace as remote
from devtool_core.runtime import naming


class RemoteWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        state = patch.dict(os.environ, {"DEVTOOL_STATE_HOME": str(Path(self.temp.name) / "state")})
        state.start()
        self.addCleanup(state.stop)
        self.root = Path(self.temp.name) / "local project"
        self.root.mkdir()
        self.prefix = Path(self.temp.name) / "persistent root"
        self.shared = self.prefix / "devtool-workdir"
        self.shared.mkdir(parents=True)
        self.shared.chmod(0o1777)
        self.dist = self.root / "dist"
        self.config = self.root / "devtool.toml"
        self.config.write_bytes(encode_document({"commands": {"doctor": ["echo", "ok"]},
                                           "prefixes": {"workdir": str(self.prefix), "image": "demo-image", "container": "demo-container"}}))
        self.arch = os.uname().machine
        self.calls = []

    def release(self, marker="first", arch=None):
        directory = self.dist / ("linux-" + (arch or self.arch))
        directory.mkdir(parents=True, exist_ok=True)
        # A copied multicall coreutils executable may reject its temporary
        # filename on some Linux runners. Bash is a standalone ELF and accepts
        # --version from arbitrary names; trailing fixture bytes give distinct
        # releases without relying on a second system utility.
        data = Path(shutil.which("bash")).read_bytes() + b"\nfixture:" + marker.encode()
        (directory / "devtool").write_bytes(data)
        (directory / "devtool.sha256").write_text(hashlib.sha256(data).hexdigest() + "  devtool\n")
        return data

    def ssh_fixture(self, argv, **kwargs):
        # Execute the exact quoted remote shell command locally in a private
        # fixture directory. No SSH process, credentials or actual hosts.
        self.calls.append((argv, "input" in kwargs))
        self.assertEqual(argv[0], "ssh")
        self.assertIn("StrictHostKeyChecking=yes", argv)
        return subprocess.run(["sh", "-c", argv[-1]], check=True, **kwargs)

    def target(self, *, workdir=None, host="lab@example.invalid", port=22, prefix=None):
        return remote.workspace_target(self.root, host, port, "", workdir, prefix or str(self.prefix))

    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(["--project", str(self.root), *args])
        return rc, out.getvalue(), err.getvalue()

    def test_plan_default_and_config_selection_are_read_only(self):
        self.assertEqual(read_project(self.config).remote_workspace_prefix, str(self.prefix))
        with patch.object(remote, "run_checked", side_effect=AssertionError("must not connect")):
            code, output, error = self.invoke("remote", "prepare", "--host", "lab@example.invalid", "--dry-run")
            self.assertEqual(code, 0, error)
            plan = json.loads(output)
            self.assertEqual(plan["status"], "planned")
            target, _, userdir = self.target()
            self.assertEqual(plan["workdir"], target.workdir)
            self.assertEqual(str(Path(plan["workdir"]).parent), userdir)
            self.assertFalse(Path(userdir).exists())
            self.assertIsNone(plan["architecture"])
            origin = naming.local_origin()
            self.assertEqual(plan["local_user"], origin.local_user)
            self.assertEqual(plan["user_prefixes"]["image"], "demo-image-" + origin.local_user_key)
            self.assertEqual(plan["labels"]["org.devtool.workspace-id"], plan["workspace_id"])
            self.assertEqual(plan["labels"]["org.devtool.local-user"], origin.local_user)
            self.assertEqual(plan["workspace_id"], naming.workspace_origin(self.root, target, origin).workspace_id)
            self.assertNotEqual(self.target(port=2222)[0].workdir, target.workdir)
            self.assertNotEqual(self.target(host="other@example.invalid")[0].workdir, target.workdir)
            self.config.write_bytes(encode_document({"commands": {"doctor": ["echo", "ok"]}}))
            code, output, error = self.invoke("remote", "prepare", "--host", "lab@example.invalid", "--dry-run")
            self.assertEqual(code, 0, error)
            self.assertTrue(json.loads(output)["workdir"].startswith("/usr/local/devtool-workdir/"))
            self.assertEqual(read_project(self.config).remote_workspace_prefix, "/usr/local")
            alt = self.root / "other.toml"
            alt.write_bytes(encode_document({"commands": {"doctor": ["echo", "ok"]}, "prefixes": {"workdir": "/srv"}}))
            code, output, error = self.invoke("remote", "prepare", "--profile", str(alt), "--host", "lab@example.invalid", "--dry-run")
            self.assertEqual(code, 0, error)
            self.assertTrue(json.loads(output)["workdir"].startswith("/srv/devtool-workdir/"))
            code, output, error = self.invoke("remote", "prepare", "--host", "lab@example.invalid", "--workdir", "/srv/my lab", "--dry-run")
            self.assertEqual(code, 0, error)
            self.assertEqual(json.loads(output)["workdir"], "/srv/my lab")
            self.assertIsNone(json.loads(output)["shared_root"])
        self.assertEqual(list(self.shared.iterdir()), [])

    def test_project_prefixes_are_forwarded_as_literal_local_environment(self):
        prefix_env = {"DEVTOOL_PREFIX_WORKDIR": str(self.prefix), "DEVTOOL_PREFIX_IMAGE": "demo-image",
                      "DEVTOOL_PREFIX_CONTAINER": "demo-container"}
        project = read_project(self.config)
        self.assertEqual(project.prefix_environment(), prefix_env)
        for args in (("plan", "doctor"), ("exec", "--dry-run", "--", "true")):
            rc, out, err = self.invoke(*args)
            self.assertEqual(rc, 0, err)
            env = json.loads(out)["steps"][0]["env"]
            self.assertEqual({k: v for k, v in env.items() if k.startswith("DEVTOOL_PREFIX_")}, prefix_env)
            origin = naming.local_origin()
            self.assertEqual(env["DEVTOOL_LOCAL_USER"], origin.local_user)
            self.assertEqual(env["DEVTOOL_USER_PREFIX_IMAGE"], "demo-image-" + origin.local_user_key)
            self.assertEqual(env["DEVTOOL_USER_PREFIX_CONTAINER"], "demo-container-" + origin.local_user_key)
            self.assertNotIn("DEVTOOL_USER_PREFIX_WORKDIR", env)
        rc, out, err = self.invoke("exec", "--json", "--", "python3", "-c",
                                   "import os; print(os.environ['DEVTOOL_PREFIX_IMAGE'])")
        self.assertEqual(rc, 0, err)
        self.assertIn("demo-image", err)
        self.config.write_bytes(encode_document({"commands": {"doctor": ["echo", "ok"]}, "prefixes": {"label": "literal {{value}}"}}))
        rc, out, err = self.invoke("plan", "doctor")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["steps"][0]["env"]["DEVTOOL_PREFIX_LABEL"], "literal {{value}}")
        with patch.dict(os.environ, {"DEVTOOL_PREFIX_IMAGE": "inherited", "DEVTOOL_USER_PREFIX_IMAGE": "inherited",
                                     "DEVTOOL_LOCAL_USER": "wrong"}):
            rc, out, err = self.invoke("exec", "--json", "--", "python3", "-c",
                                       "import os; assert 'DEVTOOL_PREFIX_IMAGE' not in os.environ; "
                                       "assert 'DEVTOOL_USER_PREFIX_IMAGE' not in os.environ; "
                                       "assert os.environ['DEVTOOL_LOCAL_USER'] != 'wrong'")
        self.assertEqual(rc, 0, err)

    def test_prefix_validation_and_reserved_environment(self):
        for data in ({"prefixes": {"bad-name": "value"}}, {"prefixes": {"password": "value"}},
                     {"prefixes": {"image": 42}}, {"prefixes": {"image": ""}},
                     {"prefixes": {"container": "bad\nname"}}, {"prefixes": []},
                     {"defaults": {"env": {"DEVTOOL_PREFIX_IMAGE": "override"}}},
                     {"defaults": {"env": {"DEVTOOL_LOCAL_USER": "override"}}},
                     {"defaults": {"env": {"DEVTOOL_USER_PREFIX_CONTAINER": "override"}}},
                     {"tasks": {"sample": {"commands": [["true"]], "secret_env": {"DEVTOOL_PREFIX_IMAGE": "SOME_SECRET"}}}}):
            self.config.write_bytes(encode_document({"commands": {"doctor": ["echo", "ok"]}, **data}))
            with self.subTest(data=data), self.assertRaises(DevtoolError):
                read_project(self.config)

    def test_invalid_prefix_and_target(self):
        for prefix in ("relative", "/srv/../tmp", "//srv", "/srv\npath", 42):
            self.config.write_bytes(encode_document({"commands": {"doctor": ["echo", "ok"]}, "prefixes": {"workdir": prefix}}))
            with self.subTest(prefix=prefix), self.assertRaises(DevtoolError):
                read_project(self.config)
        for workdir in ("relative", "/", "/srv/../other"):
            with self.assertRaises(DevtoolError):
                self.target(workdir=workdir)
        with self.assertRaises(DevtoolError):
            self.target(host="not-an-ssh-host")

    def test_create_reuse_upgrade_and_preserve_unrelated_files(self):
        first = self.release()
        target, shared, userdir = self.target()
        with patch.object(remote, "run_checked", side_effect=self.ssh_fixture):
            result = remote.prepare(self.root, target, shared, userdir, None)
            self.assertEqual(result["status"], "installed")
            workdir = Path(target.workdir)
            self.assertEqual((workdir / "devtool").read_bytes(), first)
            owner = naming.workspace_origin(self.root, target, naming.local_origin())
            self.assertEqual(json.loads((workdir / naming.OWNER_PATH).read_text()), owner.receipt())
            self.assertEqual((workdir / naming.OWNER_PATH).stat().st_mode & 0o777, 0o600)
            self.assertEqual(workdir.stat().st_mode & 0o777, 0o700)
            self.assertEqual(Path(userdir).stat().st_mode & 0o777, 0o700)
            self.assertEqual((workdir / "devtool").stat().st_mode & 0o777, 0o755)
            (workdir / "application-data").write_text("preserve")
            self.assertEqual(remote.prepare(self.root, target, shared, userdir, None)["status"], "reused")
            self.assertEqual(sum(upload for _, upload in self.calls), 1)
            second = self.release("second")
            self.assertNotEqual(first, second)
            self.assertEqual(remote.prepare(self.root, target, shared, userdir, None)["status"], "installed")
            self.assertEqual((workdir / "devtool").read_bytes(), second)
            self.assertEqual((workdir / "application-data").read_text(), "preserve")
            self.assertEqual((workdir / ".devtool-bootstrap/sha256").read_text().strip(), hashlib.sha256(second).hexdigest())

    def test_prepared_origin_reused_even_with_different_ssh_account(self):
        first = self.release()
        target, shared, userdir = self.target(workdir=str(self.prefix / "shared explicit"))
        origin = naming.Origin("origin-user", "origin-user")
        owner = naming.workspace_origin(self.root, target, origin)
        with patch.object(remote, "run_checked", side_effect=self.ssh_fixture):
            self.assertEqual(remote.prepare(self.root, target, shared, userdir, None, owner)["status"], "installed")
            remote_root = Path(target.workdir)
            cfg = remote_root / "devtool.toml"
            cfg.write_text(self.config.read_text())
            with patch.object(naming, "local_origin", return_value=naming.Origin("remote-login", "remote-login")):
                self.assertEqual(naming.project_origin(remote_root), owner)
                env = naming.project_naming_environment(read_project(cfg))
                self.assertEqual(env["DEVTOOL_LOCAL_USER"], "origin-user")
                self.assertEqual(env["DEVTOOL_USER_PREFIX_CONTAINER"], "demo-container-origin-user")
                self.assertEqual(env["DEVTOOL_WORKSPACE_ID"], owner.workspace_id)
            other = naming.workspace_origin(self.root, target, naming.Origin("other-user", "other-user"))
            transfers = sum(upload for _, upload in self.calls)
            with self.assertRaises(subprocess.CalledProcessError):
                remote.prepare(self.root, target, shared, userdir, None, other)
            self.assertEqual(sum(upload for _, upload in self.calls), transfers)
            self.assertEqual((remote_root / "devtool").read_bytes(), first)
            self.assertEqual(json.loads((remote_root / naming.OWNER_PATH).read_text()), owner.receipt())
            (remote_root / naming.OWNER_PATH).chmod(0o644)
            with self.assertRaisesRegex(DevtoolError, "unsafe remote workspace ownership"):
                naming.project_origin(remote_root)

    def test_account_key_normalization_and_uid_fallback(self):
        self.assertEqual(naming.user_key("guohao"), "guohao")
        self.assertNotEqual(naming.user_key("John_Doe"), naming.user_key("john-doe"))
        self.assertNotEqual(naming.user_key("John_Doe"), naming.user_key("john_doe"))
        self.assertRegex(naming.user_key("John_Doe"), r"^[a-z0-9][a-z0-9-]{0,31}$")
        with patch.object(naming.pwd, "getpwuid", side_effect=KeyError):
            self.assertEqual(naming.local_origin().local_user, "uid-" + str(os.getuid()))
        with patch.object(naming.socket, "gethostname", return_value="different-client"):
            changed, _, _ = self.target()
        self.assertNotEqual(changed.workdir, self.target()[0].workdir)

    def test_missing_shared_root_explicit_path_and_unmanaged_file(self):
        self.release()
        target, shared, userdir = self.target(prefix=str(self.prefix / "absent"))
        with patch.object(remote, "run_checked", side_effect=self.ssh_fixture):
            with self.assertRaises(subprocess.CalledProcessError):
                remote.prepare(self.root, target, shared, userdir, None)
            self.assertFalse(Path(shared).exists())
            workdir = self.prefix / "other lab" / "explicit"
            target, shared, userdir = self.target(workdir=str(workdir))
            self.assertEqual(remote.prepare(self.root, target, shared, userdir, None)["status"], "installed")
            (workdir / "devtool").write_bytes(b"modified")
            with self.assertRaises(subprocess.CalledProcessError):
                remote.prepare(self.root, target, shared, userdir, None)
            self.assertEqual((workdir / "devtool").read_bytes(), b"modified")
            unmanaged = self.prefix / "existing"
            unmanaged.mkdir(mode=0o700)
            (unmanaged / "devtool").write_bytes(b"unmanaged")
            (unmanaged / "devtool").chmod(0o755)
            target, shared, userdir = self.target(workdir=str(unmanaged))
            with self.assertRaises(subprocess.CalledProcessError):
                remote.prepare(self.root, target, shared, userdir, None)
            self.assertEqual((unmanaged / "devtool").read_bytes(), b"unmanaged")

    def test_unmanaged_identical_engine_is_reused_without_claiming_it(self):
        first = self.release()
        workdir = self.prefix / "preexisting"
        workdir.mkdir(mode=0o700)
        engine = workdir / "devtool"
        engine.write_bytes(first)
        engine.chmod(0o755)
        target, shared, userdir = self.target(workdir=str(workdir))
        with patch.object(remote, "run_checked", side_effect=self.ssh_fixture):
            self.assertEqual(remote.prepare(self.root, target, shared, userdir, None)["status"], "reused")
            self.assertFalse((workdir / ".devtool-bootstrap/sha256").exists())
            self.release("echo")
            with self.assertRaises(subprocess.CalledProcessError):
                remote.prepare(self.root, target, shared, userdir, None)
        self.assertEqual(engine.read_bytes(), first)

    def test_explicit_cli_prepare_returns_machine_readable_result(self):
        self.release()
        with patch.object(remote, "run_checked", side_effect=self.ssh_fixture):
            rc, out, err = self.invoke("remote", "prepare", "--host", "lab@example.invalid")
        self.assertEqual(rc, 0, err)
        result = json.loads(out)
        self.assertEqual(result["status"], "installed")
        self.assertEqual(result["architecture"], self.arch)
        self.assertTrue(Path(result["engine"]).is_file())

    def test_checksum_and_matching_architecture_before_remote_creation(self):
        data = self.release()
        target, shared, userdir = self.target()
        entry = self.dist / ("linux-" + self.arch)
        (entry / "devtool.sha256").write_text("0" * 64 + "  devtool\n")
        with patch.object(remote, "run_checked", side_effect=self.ssh_fixture):
            with self.assertRaisesRegex(DevtoolError, "SHA-256 mismatch"):
                remote.prepare(self.root, target, shared, userdir, None)
            self.assertEqual(len(self.calls), 1)
            other = "aarch64" if self.arch == "x86_64" else "x86_64"
            self.release(arch=other)
            with self.assertRaisesRegex(DevtoolError, "ELF architecture"):
                remote.engine_bytes(self.root, other)
            self.assertFalse(Path(userdir).exists())
            (entry / "devtool.sha256").write_text(hashlib.sha256(data).hexdigest() + "  devtool\n")
            (Path(userdir)).symlink_to(self.root, target_is_directory=True)
            with self.assertRaises(subprocess.CalledProcessError):
                remote.prepare(self.root, target, shared, userdir, None)
            self.assertFalse((self.root / Path(target.workdir).name).exists())

    def test_deployment_prepare_rejects_existing_git_before_installing_engine(self):
        self.release()
        workdir = self.prefix / "existing-git"
        workdir.mkdir(mode=0o700)
        (workdir / ".git").mkdir()
        target, shared, userdir = self.target(workdir=str(workdir))
        with patch.object(remote, "run_checked", side_effect=self.ssh_fixture):
            with self.assertRaises(subprocess.CalledProcessError):
                remote.prepare(self.root, target, shared, userdir, None, reject_git=True)
        self.assertFalse((workdir / "devtool").exists())
        self.assertFalse((workdir / ".devtool-bootstrap").exists())

    def test_remote_upload_checksum_failure_leaves_no_engine(self):
        data = self.release()
        target, shared, userdir = self.target()
        digest = hashlib.sha256(data).hexdigest()
        owner = naming.workspace_origin(self.root, target, naming.local_origin())
        command = ["sh", "-c", remote.INSTALLER, "devtool-prepare", target.workdir, shared, userdir, digest,
                   "install", json.dumps(owner.receipt(), sort_keys=True, separators=(",", ":"))]
        result = subprocess.run(command, input=b"bad transfer", capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"transferred engine SHA-256 differs", result.stderr)
        self.assertFalse((Path(target.workdir) / naming.OWNER_PATH).exists())
        self.assertFalse((Path(target.workdir) / "devtool").exists())
        self.assertFalse((Path(target.workdir) / ".devtool-bootstrap/sha256").exists())
        self.assertEqual(list((Path(target.workdir) / ".devtool-bootstrap").glob("engine.*")), [])


if __name__ == "__main__":
    unittest.main()
