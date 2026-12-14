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

from devtool_core.cli import main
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
