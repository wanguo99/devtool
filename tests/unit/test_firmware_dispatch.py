import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.cli import firmware
from devtool_core.model import DevtoolError


class AdapterDispatch(unittest.TestCase):
    def setUp(self):
        self.base=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.package=self.base/"image";self.package.mkdir()
        self.cache=self.base/"cache"
        self.adapter=self.package/"adapter"
        self.adapter.write_text("import sys\nraise SystemExit(0 if sys.argv[1:3] == ['firmware','deploy'] else 7)\n")
        self.sha=hashlib.sha256(self.adapter.read_bytes()).hexdigest()
        (self.package/"manifest.json").write_text(json.dumps({"adapter":{"path":"adapter","sha256":self.sha}}))

    def test_explicit_only(self):
        self.assertFalse(firmware.explicit("deploy",["--host","example"]))
        self.assertTrue(firmware.explicit("deploy",["--adapter-sha256="+self.sha]))
        self.assertFalse(firmware.explicit("build",["--adapter-sha256="+self.sha]))

    def test_plan_readonly_and_cache_for_lifecycle(self):
        args=["--image",str(self.package),"--adapter-sha256",self.sha]
        self.assertEqual(firmware.dispatch("deploy",args+["--plan-only"],root=self.cache),0)
        self.assertFalse(self.cache.exists())
        self.assertEqual(firmware.dispatch("deploy",args,root=self.cache),0)
        self.assertTrue((self.cache/self.sha).is_file())
        self.adapter.unlink()
        self.assertEqual(firmware.dispatch("status",["--adapter-sha256",self.sha],root=self.cache),7)

    def test_untrusted_or_corrupt_adapter_not_executed(self):
        with patch.object(firmware.subprocess,"run") as run:
            with self.assertRaisesRegex(DevtoolError,"independent"):
                firmware.dispatch("deploy",["--image",str(self.package),"--adapter-sha256","f"*64],root=self.cache)
            self.adapter.write_text("raise SystemExit(99)")
            with self.assertRaisesRegex(DevtoolError,"SHA-256"):
                firmware.dispatch("deploy",["--image",str(self.package),"--adapter-sha256",self.sha],root=self.cache)
            run.assert_not_called()
        self.assertFalse(self.cache.exists())

    def test_explicit_dual_approval_migration(self):
        peer=self.base/"old-adapter"
        peer.write_bytes(b"historical")
        peer_sha=hashlib.sha256(peer.read_bytes()).hexdigest()
        argv=["--adapter",str(self.adapter),"--adapter-sha256",self.sha,
              "--peer-adapter",str(peer),"--peer-adapter-sha256",peer_sha]
        self.assertTrue(firmware.explicit("adapter-upgrade",argv))
        with patch.object(firmware.subprocess,"run") as run:
            run.return_value.returncode=0
            self.assertEqual(firmware.dispatch("adapter-upgrade",argv,root=self.cache),0)
            self.assertFalse(self.cache.exists())
            self.assertIn(str(peer),run.call_args.args[0])
            self.assertEqual(firmware.dispatch("adapter-upgrade",argv+["--apply"],root=self.cache),0)
            self.assertTrue((self.cache/self.sha).is_file())
            self.assertTrue((self.cache/peer_sha).is_file())
        with patch.object(firmware.subprocess,"run") as run:
            with self.assertRaisesRegex(DevtoolError,"distinct"):
                firmware.dispatch("adapter-rollback",argv[:-1]+[self.sha],root=self.cache)
            peer.write_bytes(b"tampered")
            with self.assertRaisesRegex(DevtoolError,"SHA-256"):
                firmware.dispatch("adapter-recover",argv,root=self.cache)
            run.assert_not_called()

    def test_outside_path_and_symlink(self):
        for path in ("../adapter","/adapter"):
            (self.package/"manifest.json").write_text(json.dumps({"adapter":{"path":path,"sha256":self.sha}}))
            with self.assertRaises(DevtoolError):
                firmware.declared_adapter(self.package,self.sha)
        external=self.base/"external";external.write_bytes(self.adapter.read_bytes())
        self.adapter.unlink();self.adapter.symlink_to(external)
        (self.package/"manifest.json").write_text(json.dumps({"adapter":{"path":"adapter","sha256":self.sha}}))
        with self.assertRaises(DevtoolError):
            firmware.declared_adapter(self.package,self.sha)

    def test_cli_dispatch_without_project(self):
        from devtool_core.cli import main
        self.assertEqual(main(["deploy","--image",str(self.package),"--adapter-sha256",self.sha,"--plan-only"]),0)
