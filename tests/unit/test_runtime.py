import sys
import unittest
from unittest.mock import patch

from devtool_core.runtime import external_environment


class RuntimeTests(unittest.TestCase):
    def test_frozen_environment(self):
        with patch.object(sys, 'frozen', True, create=True):
            env=external_environment({'LD_LIBRARY_PATH':'/bundle','LD_LIBRARY_PATH_ORIG':'/original','OTHER':'yes'})
            self.assertEqual(env['LD_LIBRARY_PATH'],'/original')
            self.assertNotIn('LD_LIBRARY_PATH_ORIG',env)
            self.assertEqual(env['PYINSTALLER_RESET_ENVIRONMENT'],'1')
            original = {'LD_LIBRARY_PATH':'/bundle', '_PYI_PARENT_PROCESS_LEVEL':'1',
                        '_PYI_ARCHIVE_FILE':'/opt/tools/devtool', 'OTHER':'yes'}
            child = external_environment(original)
            self.assertNotIn('LD_LIBRARY_PATH', child)
            self.assertEqual(child['PYINSTALLER_RESET_ENVIRONMENT'], '1')
            self.assertEqual(child['OTHER'], 'yes')
            self.assertFalse(any(key.startswith('_PYI_') for key in child))
            self.assertIn('_PYI_ARCHIVE_FILE', original)
