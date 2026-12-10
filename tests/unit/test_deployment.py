from pathlib import Path
import tempfile
import unittest

from devtool_core.execution.deployment import Ledger
from devtool_core.execution.state import atomic_json, secure_directory


def snapshot(a="a1",b="b1",state="READY"):
    return {"state":state,"images":{"alpha":a,"beta":b},"compose_sha256":a+b}


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.ledger=Ledger(Path(self.tmp.name)/"scope",{"compose":"fixture"},write_json=atomic_json,prepare_directory=secure_directory)
    def tearDown(self):self.tmp.cleanup()
    def reserve(self,op,token,actual,selection=None):
        with self.ledger.lock():return self.ledger.reserve(op,token,selection or {},actual)
    def initial(self):
        self.reserve("deploy","one",None,{"first":{"id":"a1","version":"a1"},"second":{"id":"b1","version":"b1"}})
        self.ledger.complete(self.ledger.pending("one"),snapshot(),{"first":{"id":"a1","version":"a1"},"second":{"id":"b1","version":"b1"}})
        return self.ledger.read()
    def test_complete_update_rollback(self):
        initial=self.initial()
        self.reserve("update","two",snapshot(),{"first":{"id":"a2","version":"a2"}})
        self.ledger.complete(self.ledger.pending("two"),snapshot("a2"),{"first":{"id":"a2","version":"a2"}})
        doc=self.ledger.read()
        self.assertEqual(doc["current"]["roles"]["second"],{"id":"b1","version":"b1"})
        self.assertEqual(doc["previous"],initial["current"]["key"])
        self.reserve("rollback","three",snapshot("a2"))
        self.ledger.complete(self.ledger.pending("three"),snapshot(),{"first":{"id":"a1","version":"a1"},"second":{"id":"b1","version":"b1"}})
        self.assertEqual(self.ledger.read()["previous"],doc["current"]["key"])
    def test_pending_and_scope(self):
        initial=self.initial()
        self.reserve("update","two",snapshot(),{"first":{"id":"a2","version":"a2"}})
        with self.assertRaises(ValueError):self.reserve("stop","three",snapshot())
        self.ledger.fail(self.ledger.pending("two"),"failure")
        self.assertEqual(self.ledger.read()["current"],initial["current"])
        self.assertEqual(self.ledger.read()["state"],"UNKNOWN")
        with self.assertRaises(ValueError):Ledger(self.ledger.directory,{"compose":"different"},write_json=atomic_json,prepare_directory=secure_directory).read()
        self.ledger.recover(snapshot(),apply=True)
        self.assertEqual(self.ledger.read()["state"],"READY")
    def test_staged_update(self):
        self.initial()
        self.reserve("stop","two",snapshot())
        self.ledger.complete(self.ledger.pending("two"),snapshot(state="STOPPED"),{})
        self.reserve("update","three",snapshot(state="STOPPED"),{"first":{"id":"a2","version":"a2"}})
        self.ledger.stage(self.ledger.pending("three"),{"first":{"id":"a2","version":"a2"}})
        self.assertEqual(self.ledger.read()["state"],"STAGED")
        self.reserve("start","four",snapshot(state="STOPPED"))
        self.ledger.complete(self.ledger.pending("four"),snapshot("a2"),{"first":{"id":"a2","version":"a2"}})
        self.assertEqual(self.ledger.read()["state"],"READY")
    def test_old_schema_never_adopted(self):
        self.initial();doc=self.ledger.read();doc["schema"]=2
        self.ledger.write(doc)
        with self.assertRaises(ValueError):self.ledger.read()
