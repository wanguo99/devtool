"""Bounded transfer accounting using synthetic output and real local rsync."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from devtool_core.cli import main
from devtool_core.execution.transfer_history import RsyncReports, append_records
from devtool_core.model import DevtoolError
from devtool_core.runtime.rsync import prepare_rsync


STATS = """Number of files: 2 (reg: 1, dir: 1)
Number of regular files transferred: 1
Total transferred file size: 10,000 bytes
Literal data: 1,000 bytes
Matched data: 9,000 bytes
Total bytes sent: 1,024
Total bytes received: 42

sent 1,024 bytes  received 42 bytes  500.00 bytes/sec
total size is 10,000  speedup is 9.38
"""
SETTINGS = {'transfer_history': {'enabled': True, 'path': 'records/history.jsonl', 'max_records': 2}}


class TransferHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "devtool.toml"
        self.journal = self.root / "records/history.jsonl"
        env = patch.dict(os.environ, {"DEVTOOL_STATE_HOME": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)


    def entries(self):
        return [json.loads(line) for line in self.journal.read_text().splitlines()]


    def test_rsync_operands_and_option_arguments(self):
        argv = ("rsync", "-avhe", "ssh -p 2222", "--exclude", "private",
                "--password-file", "password.txt", "--", "dev@example.invalid:/one",
                "path with spaces")
        modified, info = prepare_rsync(argv)
        self.assertEqual(info, {"kind": "rsync", "dry_run": False,
                               "sources": ["dev@example.invalid:/one"],
                               "destination": "path with spaces", "direction": "receive"})
        self.assertEqual(modified[7:10], ("--stats", "--no-human-readable", "--"))
        _, info = prepare_rsync(("rsync", "-an", "rsync://user:password@example.invalid/module", "out"))
        self.assertTrue(info["dry_run"])
        self.assertEqual(info["sources"], ["rsync://example.invalid/module"])
        self.assertEqual(prepare_rsync(("rsync", "-h")), (("rsync", "-h"), {}))
        self.assertNotIn("sources", prepare_rsync(("rsync", "--unfamiliar", "value", "src", "dst"))[1])


    def test_invalid_labels_cannot_replace_measured_counters(self):
        reports = RsyncReports(5, {})
        reports.line('DEVTOOL_TRANSFER {"module":"first","sent_bytes":999}')
        reports.line('DEVTOOL_TRANSFER {"sources":"not-an-array"}')
        for line in STATS.splitlines():
            reports.line(line)
        reports.line('DEVTOOL_TRANSFER {"module":"second","direction":"receive"}')
        for line in STATS.splitlines():
            reports.line(line)
        a, b = reports.finish()
        self.assertNotIn("module", a)
        self.assertEqual(a["sent_bytes"], 1024)
        self.assertEqual(b["module"], "second")
        self.assertEqual(b["sent_bytes"], 1024)


    def test_rounded_and_incomplete_reports_never_invent_counts(self):
        reports = RsyncReports(2, {})
        for line in ("sent 1.2M bytes  received 100 bytes  1.2 bytes/sec",
                     "total size is 1.2M  speedup is 1.00",
                     "Number of files: 1", "Total bytes sent: 123"):
            reports.line(line)
        rounded, = reports.finish()
        self.assertEqual(rounded["measurement"], "unavailable")
        self.assertIsNone(rounded["sent_bytes"])
        self.assertEqual(rounded["received_bytes"], 100)
        self.assertIsNone(rounded["total_bytes"])


    def test_concurrent_writers_and_symlink_rejection(self):
        def write(index):
            append_records(self.journal, 20, [{"schema": 1, "operation_id": str(index), "measurement": "unavailable"}])
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(write, range(20)))
        self.assertEqual({item["operation_id"] for item in self.entries()}, set(map(str, range(20))))
        elsewhere = self.root / "other"
        elsewhere.write_text("do not overwrite")
        self.journal.unlink()
        self.journal.symlink_to(elsewhere)
        with self.assertRaises(OSError):
            write(21)
        self.assertEqual(elsewhere.read_text(), "do not overwrite")


    def test_label_cannot_claim_skip_or_outcome(self):
        capture = RsyncReports(10, {"kind": "deployment"})
        for bad in ('{"module":"api","measurement":"skipped"}',
                    '{"module":"api","already_present":true}',
                    '{"module":"api","status":"SUCCEEDED"}'):
            capture.line("DEVTOOL_TRANSFER " + bad)
        capture.line('{"transport":"oci-delta","image":"fixture:1","already_present":true}')
        self.assertEqual(list(capture.finish()), [])
