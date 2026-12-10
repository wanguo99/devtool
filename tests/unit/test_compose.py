from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from unittest.mock import call, patch

from devtool_core.runtime import compose


class ComposeTests(TestCase):
    def test_cleanup_uses_fixed_names_and_removes_dependents_first(self):
        services = {'database': {}, 'app': {'depends_on': ['database']}}
        selection = {'database': {'name': 'db', 'id': 'db-id'}, 'app': {'name': 'app', 'id': 'app-id'}}
        def snapshot(kind, name, *, missing=False):
            row = {'Name': '/' + name, 'Id': name + '-id', 'State': {'Running': False}}
            return row if name not in removed else None
        removed = set()
        with patch.object(compose, 'resource_snapshot', side_effect=snapshot), \
             patch.object(compose, 'run_checked', side_effect=lambda args, **_: removed.add(args[-1][:-3])) as run:
            compose.remove_containers(services, selection, resume=True)
        self.assertEqual(run.call_args_list, [
            call(['docker', 'container', 'rm', 'app-id'], stdout=compose.sys.stderr),
            call(['docker', 'container', 'rm', 'db-id'], stdout=compose.sys.stderr),
        ])

    def test_cleanup_refuses_running_containers_and_attached_networks(self):
        services = {'app': {}}
        selected = {'app': {'name': 'app', 'id': 'app-id'}}
        with patch.object(compose, 'resource_snapshot', return_value={'Id': 'app-id', 'State': {'Running': True}}), \
             patch.object(compose, 'run_checked') as run:
            with self.assertRaisesRegex(ValueError, 'Stop the container'):
                compose.remove_containers(services, selected)
            run.assert_not_called()
        with patch.object(compose, 'resource_snapshot', return_value={'Id': 'net-id', 'Containers': {'app-id': {}}}), \
             patch.object(compose, 'run_checked') as run:
            with self.assertRaisesRegex(ValueError, 'still in use'):
                compose.remove_network('network', 'net-id')
            run.assert_not_called()

    def test_rollback_activates_previous_compose_after_verifying_it(self):
        path = Path('/runtime/compose.yaml')
        previous = b'previous compose'
        calls = []
        callbacks = {
            'stop': lambda: calls.append('stop'),
            'write': lambda dest, data: calls.append((dest, data)),
            'activate': lambda: calls.append('activate') or 'ready',
        }
        with self.assertRaisesRegex(ValueError, 'recorded revision'):
            compose.restore_revision(path, previous, '0' * 64, **callbacks)
        self.assertEqual(calls, [])
        self.assertEqual(compose.restore_revision(path, previous, sha256(previous).hexdigest(), **callbacks), 'ready')
        self.assertEqual(calls, ['stop', (path, previous), 'activate'])
