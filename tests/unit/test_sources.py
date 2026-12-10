import json
import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.profile import encode_document
from devtool_core.config import read_project
from devtool_core.model import DevtoolError
from devtool_core.planning.planner import make_plan, action_task
from devtool_core.sources.git import prepare_source
from devtool_core.sources.groups import source_tasks


def git(cwd,*args):
    return subprocess.check_output(['git','-C',str(cwd),*args],text=True,stderr=subprocess.DEVNULL).strip()


class SourceTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.base=Path(t.name);self.root=self.base/'project';self.root.mkdir()
        self.origin=self.base/'origin';self.origin.mkdir();git(self.origin,'init','--initial-branch=main')
        git(self.origin,'config','user.name','Fixture');git(self.origin,'config','user.email','fixture@example.invalid');git(self.origin,'config','commit.gpgsign','false')
        (self.origin/'app').write_text('one');git(self.origin,'add','app');git(self.origin,'commit','-m','one')
        self.first=git(self.origin,'rev-parse','HEAD')
        env=patch.dict(os.environ,{'GIT_ALLOW_PROTOCOL':'file'});env.start();self.addCleanup(env.stop)

    def test_declarative_source_group_default_exclusion(self):
        cfg = self.root / 'devtool.toml'
        cfg.write_bytes(encode_document({"tasks": {
            "ran": {"radio": {"source": {"url": "https://example.invalid/radio.git", "branch": "main"}},
                    "old": {"source": {"url": "https://example.invalid/old.git"}, "status": "disabled"}},
            "extra": {"optional": {"source": {"url": "https://example.invalid/optional.git"}, "default": False}}
        }}))
        project=read_project(cfg)
        self.assertEqual(make_plan(project,action_task(project,'download')).tasks,('source.download.radio','download.all'))
        self.assertEqual(make_plan(project,action_task(project,'download','extra')).tasks,('source.download.optional','download.extra'))
        self.assertFalse((self.root/'source').exists())
        self.assertIn('sources',make_plan(project,'download.all').steps[0].argv[2])

    def test_real_clone_fetch_preserves_dirty_head(self):
        dest=self.root/'source/app';url=str(self.origin)
        prepare_source('clone',self.root,'source/app',url,branch='main')
        (dest/'app').write_text('local uncommitted')
        (self.origin/'app').write_text('two');git(self.origin,'add','app');git(self.origin,'commit','-m','two')
        second=git(self.origin,'rev-parse','HEAD')
        prepare_source('clone',self.root,'source/app',url,branch='main')
        self.assertEqual(git(dest,'rev-parse','origin/main'),self.first)
        prepare_source('update',self.root,'source/app',url,branch='main')
        self.assertEqual(git(dest,'rev-parse','origin/main'),second)
        self.assertEqual(git(dest,'rev-parse','HEAD'),self.first)
        self.assertEqual((dest/'app').read_text(),'local uncommitted')
        with self.assertRaisesRegex(DevtoolError,'origin mismatch'):
            prepare_source('clone',self.root,'source/app',str(self.base/'other'))

    def test_pinned_revision_and_path_overlap(self):
        prepare_source('clone',self.root,'pinned',str(self.origin),revision=self.first)
        self.assertEqual(git(self.root/'pinned','rev-parse','HEAD'),self.first)
        self.assertEqual(git(self.root/'pinned','rev-parse','--abbrev-ref','HEAD'),'HEAD')
        with self.assertRaisesRegex(DevtoolError,'overlap'):
            source_tasks({'x':{'url':'x','path':'a'},'y':{'url':'y','path':'a/b'}},self.root)
        for path in ('../other','/tmp/bad','.git'):
            with self.assertRaises(DevtoolError): prepare_source('clone',self.root,path,str(self.origin))

    def test_source_aliases_and_symlinks_rejected(self):
        physical = self.root / 'source/app'
        prepare_source('clone', self.root, 'source/app', str(self.origin), branch='main')
        path = self.root / 'source/core/app'
        path.parent.mkdir()
        path.symlink_to(physical)
        with self.assertRaisesRegex(DevtoolError, 'symlink'):
            source_tasks({'app': {'url': str(self.origin), 'path': 'source/core/app'}}, self.root)
        with self.assertRaisesRegex(DevtoolError, 'invalid Git source'):
            source_tasks({'app': {'url': str(self.origin), 'aliases': ['source/old']}}, self.root)
        with self.assertRaisesRegex(DevtoolError, 'symlink'):
            prepare_source('clone', self.root, 'source/core/app', str(self.origin))
        self.assertTrue(path.is_symlink())
        self.assertTrue((physical / '.git').is_dir())

    def test_submodules_initialize_missing_without_resetting_existing(self):
        child=self.base/'child';child.mkdir();git(child,'init','--initial-branch=main')
        git(child,'config','user.name','Fixture');git(child,'config','user.email','fixture@example.invalid');git(child,'config','commit.gpgsign','false')
        (child/'child.txt').write_text('original');git(child,'add','child.txt');git(child,'commit','-m','child')
        git(self.origin,'submodule','add',str(child),'vendor/child');git(self.origin,'commit','-am','submodule')
        prepare_source('clone',self.root,'with-submodule',str(self.origin),submodules=True)
        checkout=self.root/'with-submodule/vendor/child';self.assertTrue((checkout/'child.txt').exists())
        head=git(checkout,'rev-parse','HEAD');(checkout/'child.txt').write_text('dirty')
        prepare_source('update',self.root,'with-submodule',str(self.origin),submodules=True)
        self.assertEqual(git(checkout,'rev-parse','HEAD'),head)
        self.assertEqual((checkout/'child.txt').read_text(),'dirty')
