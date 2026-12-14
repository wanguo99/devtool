import json
import os
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from devtool_core.runtime import external_environment, helper_command
from devtool_core.cli.internal import internal_main
from devtool_core.model import Target
from devtool_core.delivery import ssh


class RuntimeTests(unittest.TestCase):
    def test_frozen_helper_and_environment(self):
        with patch.object(sys,'frozen',True,create=True), patch.object(sys,'executable','/opt/tools/devtool'):
            self.assertEqual(helper_command('transport'),('/opt/tools/devtool','_internal','transport'))
            env=external_environment({'LD_LIBRARY_PATH':'/bundle','LD_LIBRARY_PATH_ORIG':'/original','OTHER':'yes'},executable='/opt/tools/devtool')
            self.assertEqual(env['LD_LIBRARY_PATH'],'/original')
            self.assertNotIn('LD_LIBRARY_PATH_ORIG',env)
            self.assertEqual(env['PYINSTALLER_RESET_ENVIRONMENT'],'1')
            original = {'LD_LIBRARY_PATH':'/bundle', '_PYI_PARENT_PROCESS_LEVEL':'1',
                        '_PYI_ARCHIVE_FILE':'/opt/tools/devtool', 'OTHER':'yes'}
            child = external_environment(original, executable='/usr/bin/python3')
            self.assertNotIn('LD_LIBRARY_PATH', child)
            self.assertEqual(child['PYINSTALLER_RESET_ENVIRONMENT'], '1')
            self.assertEqual(child['OTHER'], 'yes')
            self.assertFalse(any(key.startswith('_PYI_') for key in child))
            self.assertIn('_PYI_ARCHIVE_FILE', original)
        self.assertEqual(helper_command('transport')[1:],('-m','devtool_core.transport'))


    def test_transport_preserves_unknown_ssh_exit(self):
        import contextlib
        import io
        import subprocess
        from devtool_core.cli.transport import main
        argv = ["oci-delta", "--host", "dev@example.invalid", "--workdir", "/srv/demo",
                "--image", "fixture:1", "--destination", "cache"]
        with patch("devtool_core.delivery.oci.send_candidate",
                   side_effect=subprocess.CalledProcessError(255, ["ssh"])), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(argv), 255)
