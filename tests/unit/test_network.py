import unittest

from devtool_core.model import DevtoolError
from devtool_core.runtime.compose import resources


class ExternalNetwork(unittest.TestCase):
    def test_named(self):
        resources({"networks": {"shared": {"external": True, "name": "demo_shared"}}}, {})

    def test_invalid(self):
        base = {"external": True, "name": "demo_shared"}
        for row in [{"external": True}, {"name": "demo_shared"}, dict(base, external=1),
                    dict(base, ipam={}), dict(base, labels={}), dict(base, name="host"),
                    dict(base, name="bridge"), dict(base, name="../bad")]:
            with self.assertRaises(DevtoolError):
                resources({"networks": {"demo": row}}, {})
        with self.assertRaises(DevtoolError):
            resources({"volumes": {"data": base}}, {})
