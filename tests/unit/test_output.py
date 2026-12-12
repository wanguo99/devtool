import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.cli import main
from devtool_core.runtime.output import output_root, prepare_output
from devtool_core.model import DevtoolError


class OutputTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name); self.root = self.base/'project'; self.root.mkdir()
        inherited = {"DEVTOOL_STATE_HOME", "DEVTOOL_OUTPUT_ROOT", "DEVTOOL_OUTPUT_PROJECT_ROOT"}
        env = patch.dict(os.environ, {k: v for k, v in os.environ.items() if k not in inherited}, clear=True)
        env.start(); self.addCleanup(env.stop)
        (self.root/'configs').mkdir()
        (self.root/'configs/base.toml').write_text('[commands]\ncheck = ["echo", "ok"]\n')
        (self.root/'configs/other.toml').write_text('include="base.toml"\n[commands]\ncheck = ["echo", "other"]\n')

    def call(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code=main(['--project',str(self.root),*args])
        return code,out.getvalue(),err.getvalue()

    def test_selection_migrate_and_read_only_plan(self):
        old=self.root/'.devtool.toml'; old.symlink_to('configs/base.toml')
        self.assertEqual(self.call('plan','check')[0],0)
        self.assertFalse((self.root/'output').exists())
        self.assertEqual(self.call('config','--migrate')[0],0)
        new=self.root/'output/.devtool.toml'; self.assertEqual(new.readlink(),Path('../configs/base.toml'))
        self.assertEqual(old.readlink(),Path('configs/base.toml'))
        self.assertEqual(self.call('-c','configs/other.toml','plan','check')[0],0)
        self.assertEqual(new.resolve(),old.resolve())

    def test_dangling_json_and_explicit_reselection(self):
        old=self.root/'.devtool.json'; old.symlink_to('missing.json')
        result=self.call('config','--show'); self.assertNotEqual(result[0],0); self.assertIn('missing.json',result[2])
        self.assertNotEqual(self.call('config','--migrate')[0],0)
        self.assertFalse((self.root/'output').exists())
        self.assertEqual(self.call('config','configs/base.toml')[0],0)
        self.assertEqual(old.readlink(),Path('missing.json'))

    def test_custom_root_and_workspace_collision(self):
        custom=self.base/'disk'; other=self.base/'other'; other.mkdir()
        with patch.dict(os.environ,{'DEVTOOL_OUTPUT_ROOT':str(custom)}):
            self.assertEqual(self.call('config','configs/base.toml')[0],0)
            self.assertEqual((custom/'.devtool.toml').resolve(),self.root/'configs/base.toml')
            with self.assertRaisesRegex(DevtoolError,'another workspace'):
                output_root(other)
        self.assertFalse((self.root/'output').exists())
        with patch.dict(os.environ,{'DEVTOOL_OUTPUT_ROOT':str(self.base/'second')}):
            self.assertEqual(self.call('config','configs/other.toml')[0],0)
        self.assertEqual((custom/'.devtool.toml').resolve(),self.root/'configs/base.toml')

    def test_operations_survive_build_cleanup(self):
        self.assertEqual(self.call('config','configs/base.toml')[0],0)
        result=self.call('check','--json'); self.assertEqual(result[0],0,result[2])
        row=json.loads(result[1]); logs=Path(row['log_directory']); self.assertTrue(logs.is_dir())
        root=self.root/'output'; self.assertTrue(logs.is_relative_to(root/'build'))
        shutil.rmtree(root/'build')
        self.assertEqual(self.call('config','--show')[0],0)
        self.assertEqual(json.loads(self.call('history')[1])[0]['id'],row['id'])
        self.assertFalse((self.root/'.cache').exists())

    def test_config_snapshot_is_resolved_once(self):
        import sys
        from devtool_core.config.loader import read_project
        from devtool_core.planning.planner import make_plan
        from devtool_core.execution.runner import execute
        profile=self.root/'configs/base.toml'
        # Use encoder to avoid nested TOML quoting.
        from devtool_core.profile import encode_document
        profile.write_bytes(encode_document({'commands':{'check':[sys.executable,'-c','import os; from pathlib import Path; Path("observed").write_bytes(Path(os.environ["DEVTOOL_EFFECTIVE_CONFIG"]).read_bytes())']}}))
        plan=make_plan(read_project(profile,root=self.root),'check')
        profile.write_text('[commands]\ncheck=["false"]\n')
        self.assertEqual(execute(plan),0)
        self.assertEqual((self.root/'observed').read_bytes(),plan.effective_config)

    def test_unsafe_root(self):
        link=self.root/'output'; link.symlink_to(self.base,target_is_directory=True)
        with self.assertRaisesRegex(DevtoolError,'unsafe output root'):
            prepare_output(self.root)
