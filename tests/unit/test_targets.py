import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

from devtool_core.runtime.targets import ssh_command, remote_child
from devtool_core.model import DevtoolError, Target
from devtool_core.delivery import registry, rsync, ssh
from devtool_core.artifacts.tree import tree_identity


HEADER = {'schema': 1,
          'project': {'name': 'fixture'},
          'parameters': {'host': {'default': 'dev@example.invalid'},
                         'message': {'default': 'a b; $(literal)'}},
          'targets': {'lab': {'kind': 'ssh', 'host': '{{host}}', 'workdir': '/srv/demo path', 'port': 2222},
                      'container': {'kind': 'docker', 'container': 'demo-app', 'workdir': '/app'}}}


class TargetTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.config = self.root / 'devtool.toml'


    def test_local_rsync_incremental_tree_matches_digest(self):
        if not shutil.which('rsync'): self.skipTest('rsync not installed')
        source=self.root/'src'; source.mkdir(); dest=self.root/'dest'; dest.mkdir()
        (source/'app').write_text('version1'); (source/'ln').symlink_to('app')
        args=[*rsync.rsync_options(),'--',str(source)+'/',str(dest)+'/']
        subprocess.run(args,check=True,capture_output=True)
        self.assertEqual(tree_identity(source)['sha256'],tree_identity(dest)['sha256'])
        (source/'app').write_text('version2')
        subprocess.run(args,check=True,capture_output=True)
        self.assertEqual(tree_identity(source)['sha256'],tree_identity(dest)['sha256'])
        (source/'escape').symlink_to('../outside')
        with self.assertRaises(DevtoolError): tree_identity(source)
        self.assertTrue((dest/'ln').is_symlink())

    def test_target_prepare_rejects_symlink(self):
        (self.root/'link').symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaises(DevtoolError): ssh.prepare_directory(self.root,'link/out')
        self.assertTrue(ssh.prepare_directory(self.root,'stage/v1').is_dir())

    def test_registry_identity_mismatch_stops(self):
        target=Target('lab','ssh','/srv/demo','app@example.invalid')
        with patch.object(registry,'docker_identity',side_effect=['sha256:'+'a'*64+' linux/amd64','sha256:'+'b'*64+' linux/amd64']), patch.object(registry,'run_checked') as local, patch.object(registry,'remote') as remote:
            with self.assertRaisesRegex(DevtoolError,'does not match'):
                registry.registry(target,'example.invalid/demo:1','example.invalid/demo:1')
            local.assert_called_once_with(['docker','push','example.invalid/demo:1'])
            self.assertEqual(remote.call_count,2)

    def test_rsync_verify_after_transfer_and_source_change(self):
        source=self.root/'src'; source.mkdir(); (source/'app').write_text('a')
        target=Target('lab','ssh','/srv/demo','app@example.invalid')
        with patch.object(ssh,'remote') as remote, patch.object(rsync,'run_checked') as call:
            rsync.rsync_tree(target,source,'release')
            self.assertIn('prepare-tree', remote.call_args_list[0].args[1])
            self.assertIn('verify-tree', remote.call_args_list[1].args[1])
            self.assertNotIn('--delete',call.call_args.args[0])
        def mutate(*args,**kwargs): (source/'app').write_text('changed')
        with patch.object(ssh,'remote') as remote, patch.object(rsync,'run_checked',side_effect=mutate):
            with self.assertRaisesRegex(DevtoolError,'changed during transfer'):
                rsync.rsync_tree(target,source,'release')
            self.assertEqual(remote.call_count,1)
