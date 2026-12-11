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

from devtool_core.profile import encode_document
from devtool_core.cli import main
from devtool_core.config import read_project
from devtool_core.execution.runner import execute
from devtool_core.execution.transfer_history import RsyncReports, append_records
from devtool_core.model import DevtoolError
from devtool_core.planning.planner import make_plan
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

    def plan(self, body, task="sync", settings=SETTINGS):
        self.config.write_bytes(encode_document({**settings, **body}))
        return make_plan(read_project(self.config), task)

    def run_plan(self, plan, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = execute(plan, **kwargs)
        return code, out.getvalue(), err.getvalue()

    def cli(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = main(["--project", str(self.root), *argv])
        return code, out.getvalue(), err.getvalue()

    def entries(self):
        return [json.loads(line) for line in self.journal.read_text().splitlines()]

    def test_configuration_defaults_disabled_and_readonly_plan(self):
        body = {'commands': {'sync': ['rsync', '-az', 'file', 'dev@example.invalid:/stage/']}}
        plain = self.plan(body, settings={})
        disabled = self.plan(body, settings={'transfer_history': {'enabled': False}})
        self.assertEqual(plain.public(), disabled.public())
        self.assertEqual(disabled.transfer_history.max_records, 1000)
        self.assertEqual(disabled.transfer_history.path, self.root / "output/state/transfer-history.jsonl")
        enabled = self.plan(body)
        self.assertEqual(enabled.public()["transfer_history"]["path"], str(self.journal))
        self.assertEqual(enabled.steps[0].transfer_info["direction"], "send")
        self.assertEqual(enabled.steps[0].env, {"LC_ALL": "C", "DEVTOOL_CONFIG": str(self.config), "DEVTOOL_PROJECT_ROOT": str(self.root)})
        self.assertEqual(enabled.steps[0].argv[-2:], ("--stats", "--no-human-readable"))
        self.assertEqual(self.cli("validate")[0], 0)
        self.assertEqual(self.cli("plan", "sync")[0], 0)
        self.cli("sync", "--check")
        self.assertFalse(self.journal.parent.exists())
        self.assertFalse((self.root / "state").exists())
        for value in ({"enabled": "true"}, {"enabled": 1}, {"max_records": 0},
                      {"max_records": -1}, {"max_records": True}, {"max_records": 1.5},
                      {"max_records": sys.maxsize + 1}, {"path": ""}, {"path": 1},
                      {"path": "/"}, {"unrecognized": True}):
            with self.subTest(value=value), self.assertRaises(DevtoolError):
                self.plan(body, settings={"transfer_history": value})
        absolute = self.root / "other/file.jsonl"
        self.assertEqual(self.plan(body, settings={"transfer_history": {"path": str(absolute)}}).transfer_history.path, absolute)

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

    @unittest.skipUnless(shutil.which("rsync"), "rsync not installed")
    def test_actual_incremental_rsync_and_retention(self):
        (self.root / "source").mkdir()
        (self.root / "dest").mkdir()
        (self.root / "source" / "large.bin").write_bytes(b"a" * 1024 * 1024)
        plan = self.plan({'commands': {'sync': ['rsync', '-azhh', 'source/', 'dest/']}})
        code, output, _ = self.run_plan(plan, log_limit=0)
        self.assertEqual(code, 0)
        first, = self.entries()
        self.assertEqual(first["measurement"], "rsync")
        self.assertEqual(first["sources"], ["source/"])
        self.assertEqual(first["destination"], "dest/")
        self.assertEqual(first["files_transferred"], 1)
        self.assertEqual(first["transferred_file_bytes"], 1024 * 1024)
        self.assertIn(f'Total bytes sent: {first["sent_bytes"]}\n', output)
        self.assertIn(f'Total bytes received: {first["received_bytes"]}\n', output)
        self.assertLess(first["sent_bytes"], first["transferred_file_bytes"])
        self.assertEqual(first["total_bytes"], first["sent_bytes"] + first["received_bytes"])
        self.assertEqual(self.run_plan(plan)[0], 0)
        second = self.entries()[-1]
        self.assertEqual(second["files_transferred"], 0)
        self.assertEqual(second["transferred_file_bytes"], 0)
        self.assertGreater(second["total_bytes"], 0)
        self.assertLess(second["total_bytes"], first["total_bytes"])
        (self.root / "source" / "new").write_text("new")
        self.assertEqual(self.cli("exec", "--", "rsync", "-an", "source/", "dest/")[0], 0)
        latest = self.entries()
        self.assertEqual(len(latest), 2)
        self.assertEqual(latest[0], second)
        self.assertTrue(latest[1]["dry_run"])
        self.assertEqual(latest[1]["task"], "exec")
        self.assertFalse((self.root / "dest" / "new").exists())
        self.assertEqual(self.journal.stat().st_mode & 0o777, 0o600)

    def test_multiple_script_reports_failed_and_unavailable(self):
        script = f"print({STATS!r}); print('sent 50 bytes  received 100 bytes  1.2 bytes/sec'); print('total size is 0  speedup is 0.00 (DRY RUN)'); raise SystemExit(7)"
        body = {"commands": {"deploy.api": [sys.executable, "-c", script]}}
        plan = self.plan(body, "deploy.api")
        self.assertEqual(self.run_plan(plan, log_limit=10)[0], 7)
        a, b = self.entries()
        self.assertEqual((a["sent_bytes"], a["received_bytes"], a["total_bytes"]), (1024, 42, 1066))
        self.assertEqual(a["literal_bytes"], 1000)
        self.assertEqual(a["matched_bytes"], 9000)
        self.assertEqual(a["report_index"], 1)
        self.assertEqual(b["report_index"], 2)
        self.assertTrue(b["dry_run"])
        self.assertEqual(b["total_bytes"], 150)
        self.assertEqual(a["task"], "deploy.api")
        self.assertEqual(a["status"], "FAILED")
        self.assertEqual(a["exit_code"], 7)
        plan = self.plan({'commands': {'deploy.api': ['true']}}, "deploy.api")
        self.assertEqual(self.run_plan(plan)[0], 0)
        missing = self.entries()[-1]
        self.assertEqual(missing["measurement"], "unavailable")
        self.assertIsNone(missing["total_bytes"])
        self.assertEqual(missing["status"], "SUCCEEDED")

    def test_scripted_transfer_labels_correlate_reports(self):
        ran = {"module": "ran", "sources": ["payloads/ran/"],
               "destination": "dev@example.invalid:/stage/ran/", "direction": "send",
               "target": "dev@example.invalid"}
        core = {"module": "core", "sources": ["payloads/core/"]}
        script = ("print('DEVTOOL_TRANSFER '+" + repr(json.dumps(ran)) + "); "
                  "print(" + repr(STATS) + "); "
                  "print('DEVTOOL_TRANSFER '+" + repr(json.dumps(core)) + "); "
                  "raise SystemExit(7)")
        body = {"commands": {"deploy": [sys.executable, "-c", script]}}
        self.assertEqual(self.run_plan(self.plan(body, "deploy"))[0], 7)
        first, second = self.entries()
        self.assertEqual(first["module"], "ran")
        self.assertEqual(first["target"], "dev@example.invalid")
        self.assertEqual(first["sources"], ["payloads/ran/"])
        self.assertEqual(first["total_bytes"], 1066)
        self.assertEqual(second["module"], "core")
        self.assertIsNone(second["total_bytes"])
        self.assertEqual(second["measurement"], "unavailable")
        self.assertEqual(second["status"], "FAILED")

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

    @unittest.skipUnless(shutil.which("rsync"), "rsync not installed")
    def test_actual_upload_and_download_via_local_remote_shell_fixture(self):
        # Exercise rsync's client/server protocol in both directions without
        # a network connection. The "remote shell" only starts a local child.
        wrapper = self.root / "local-rsh"
        wrapper.write_text('#!/bin/sh\nshift\nexec "$@"\n')
        wrapper.chmod(0o700)
        source = self.root / "payload"
        source.write_bytes(os.urandom(32768))
        remote = self.root / "remote-file"
        restored = self.root / "restored"
        upload = ["rsync", "-a", "-e", str(wrapper), "--", str(source), f"fixture:{remote}"]
        download = ["rsync", "-a", "-e", str(wrapper), "--", f"fixture:{remote}", str(restored)]
        body = {"commands": {"sync": [upload, download]}}
        self.assertEqual(self.run_plan(self.plan(body))[0], 0)
        self.assertEqual(source.read_bytes(), restored.read_bytes())
        sent, received = self.entries()
        self.assertEqual(sent["direction"], "send")
        self.assertGreater(sent["sent_bytes"], sent["received_bytes"])
        self.assertEqual(received["direction"], "receive")
        self.assertGreater(received["received_bytes"], received["sent_bytes"])
        self.assertEqual(sent["destination"], f"fixture:{remote}")
        self.assertEqual(received["sources"], [f"fixture:{remote}"])

    def test_native_transfer_records_names_and_skipped_oci(self):
        body = {'targets': {'lab': {'kind': 'ssh', 'host': 'dev@example.invalid', 'workdir': '/srv/demo'}},
             'tasks': {'deploy.api': {'target': 'lab',
                                      'transfers': [{'kind': 'rsync',
                                                     'target': 'lab',
                                                     'source': 'dist/api',
                                                     'destination': 'stage/api'},
                                                    {'kind': 'oci-delta',
                                                     'target': 'lab',
                                                     'image': 'example.invalid/api:1',
                                                     'destination': 'cache'},
                                                    {'kind': 'registry',
                                                     'target': 'lab',
                                                     'image': 'example.invalid/api:2'}],
                                      'commands': [['./activate.sh']]}}}
        plan = self.plan(body, "deploy.api", {"transfer_history": {**SETTINGS["transfer_history"], "max_records": 10}})
        def step_output(step, *args, observer=None, progress=None):
            if step.transfer_info.get("kind") == "rsync":
                for line in STATS.splitlines():
                    observer(line)
            elif step.transfer_info.get("kind") == "oci-delta":
                from devtool_core.delivery.oci import send_candidate
                from devtool_core.model import Target
                from devtool_core.runtime.transfer_receipts import RECEIPT_ENV
                with patch.dict(os.environ, {RECEIPT_ENV: step.env[RECEIPT_ENV]}), \
                        patch("devtool_core.delivery.oci.docker_identity", return_value="sha256:" + "a"*64 + " linux/amd64"), \
                        contextlib.redirect_stdout(io.StringIO()) as result:
                    send_candidate(Target("transfer", "ssh", "/srv/demo", "dev@example.invalid"),
                                   "example.invalid/api:1", "cache")
                observer(result.getvalue())
            return 0, False
        with patch("devtool_core.execution.runner.run_step", side_effect=step_output):
            self.assertEqual(self.run_plan(plan)[0], 0)
        files, image, registry, activation = self.entries()
        self.assertEqual(files["sources"], ["dist/api"])
        self.assertEqual(files["destination"], "stage/api")
        self.assertEqual(files["direction"], "send")
        self.assertEqual(files["target"], "lab")
        self.assertEqual(files["total_bytes"], 1066)
        self.assertEqual(image["image"], "example.invalid/api:1")
        self.assertEqual(image["measurement"], "skipped")
        self.assertEqual(image["total_bytes"], 0)
        self.assertEqual(registry["kind"], "registry")
        self.assertIsNone(registry["total_bytes"])
        self.assertEqual(activation["kind"], "ssh")
        self.assertIsNone(activation["total_bytes"])
        self.assertEqual(len({item["operation_id"] for item in self.entries()}), 1)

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

    def test_disabled_and_unrelated_operations_do_not_create_journal(self):
        plan = self.plan({'commands': {'sync': ['true']}})
        self.assertEqual(self.run_plan(plan)[0], 0)
        self.assertFalse(self.journal.exists())
        plan = self.plan({'commands': {'deploy.api': ['true']}}, "deploy.api",
                         {"transfer_history": {**SETTINGS["transfer_history"], "enabled": False}})
        self.assertEqual(self.run_plan(plan)[0], 0)
        self.assertFalse(self.journal.exists())

    def test_deployment_alias_labels_opaque_update_task(self):
        plan = self.plan({'commands': {'update.api': ['true']}, 'aliases': {'deploy.api': 'update.api'}},
                         "deploy.api")
        self.assertEqual(self.run_plan(plan)[0], 0)
        item, = self.entries()
        self.assertEqual(item["task"], "update.api")
        self.assertEqual(item["kind"], "deployment")
        self.assertIsNone(item["total_bytes"])

    def test_unknown_ssh_outcome_is_recorded(self):
        plan = self.plan({'targets': {'lab': {'kind': 'ssh', 'host': 'dev@example.invalid', 'workdir': '/srv/demo'}},
             'tasks': {'sync': {'target': 'lab', 'commands': [['true']]}}})
        with patch("devtool_core.execution.runner.run_step", return_value=(255, False)):
            self.assertEqual(self.run_plan(plan)[0], 255)
        item, = self.entries()
        self.assertEqual(item["status"], "INTERRUPTED_UNKNOWN")
        self.assertEqual(item["target"], "lab")
        self.assertIsNone(item["total_bytes"])

    def test_timeout_record_and_history_error_do_not_change_exit_code(self):
        body = {"tasks": {"deploy.api": {"commands": [[sys.executable, "-c", "import time; time.sleep(15)"]], "timeout": 1}}}
        plan = self.plan(body, "deploy.api")
        self.assertEqual(self.run_plan(plan)[0], 124)
        item, = self.entries()
        self.assertEqual(item["status"], "TIMED_OUT")
        self.assertIsNone(item["sent_bytes"])
        self.journal.write_text("not a journal\n")
        plan = self.plan({'commands': {'deploy.api': ['true']}}, "deploy.api")
        code, _, error = self.run_plan(plan)
        self.assertEqual(code, 0)
        self.assertIn("transfer history:", error)
        self.assertEqual(self.journal.read_text(), "not a journal\n")
        code, history, _ = self.cli("history", "--limit", "1")
        self.assertEqual(code, 0)
        self.assertIn("transfer_history_error", json.loads(history)[0]["steps"][0])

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

    def test_path_metadata_is_redacted(self):
        secret = "fixture-private-secret-value"
        plan = self.plan({"commands": {"sync": ["rsync", "-a", secret, "dev@example.invalid:/stage/"]}})
        with patch.dict(os.environ, {"FIXTURE_TOKEN": secret}), patch("devtool_core.execution.runner.run_step", return_value=(0, False)):
            self.assertEqual(self.run_plan(plan)[0], 0)
        self.assertNotIn(secret, self.journal.read_text())
        self.assertEqual(self.entries()[0]["sources"], ["[REDACTED]"])


    def test_configured_rsync_step_module_label(self):
        plan = self.plan({"tasks": {"sync": {"steps": [
            {"command": ["rsync", "-a", "src/", "dev@example.invalid:/stage/"],
             "transfer_module": "component"}
        ]}}})
        self.assertEqual(plan.steps[0].transfer_info["module"], "component")

    @unittest.skipUnless(shutil.which("rsync"), "rsync not installed")
    def test_scripted_verified_oci_skip_mixed_with_rsync_unknown_and_failure(self):
        # Only the real transport helper creates receipts. The Docker and SSH
        # programs below return a controlled identity, without contacting hosts.
        identity = "sha256:" + "b"*64 + " linux/amd64"
        for name in ("docker", "ssh"):
            fake = self.root / name
            fake.write_text("#!/bin/sh\nprintf '%s\\n' '" + identity + "'\n")
            fake.chmod(0o700)
        (self.root / "payload").write_bytes(b"fixture" * 256)
        script = self.root / "deploy.py"
        script.write_text("""
import json, os, subprocess, sys
from pathlib import Path
def label(module, **kwargs):
    print("DEVTOOL_TRANSFER " + json.dumps({"module": module, **kwargs}), flush=True)
def helper():
    return subprocess.check_output([sys.executable, "-m", "devtool_core.transport", "oci-delta",
        "--host", "dev@example.invalid", "--workdir", "/srv/demo", "--image", "fixture:1",
        "--destination", "cache"], text=True)
label("files", sources=["payload"], direction="local")
subprocess.run(["rsync", "-a", "--stats", "--no-human-readable", "payload", "copy"], check=True,
               env={**os.environ, "LC_ALL": "C"})
label("cached", image="fixture:1", target="example.invalid", direction="send")
result = helper()
print(result, end="", flush=True)
Path("forwarded.json").write_text(result)
label("plain-output")
print(json.dumps({"transport":"oci-delta","image":"fixture:1","already_present":True}), flush=True)
label("replay")
print(result, end="", flush=True)
label("mismatched", image="different:1")
print(helper(), end="", flush=True)
label("wrong-target", target="other.invalid")
print(helper(), end="", flush=True)
label("failed")
raise SystemExit(7)
""")
        body = {"tasks": {"deploy.api": {"commands": [[sys.executable, str(script)]],
                  "env": {"PATH": str(self.root) + os.pathsep + os.environ["PATH"],
                          "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}}}}
        settings = {"transfer_history": {**SETTINGS["transfer_history"], "max_records": 20}}
        code, out, err = self.run_plan(self.plan(body, "deploy.api", settings))
        self.assertEqual(code, 7, out + err)
        files, skip, plain, replay, mismatch, wrong_target, failed = self.entries()
        self.assertEqual([r["module"] for r in self.entries()],
                         ["files", "cached", "plain-output", "replay", "mismatched", "wrong-target", "failed"])
        self.assertEqual(files["measurement"], "rsync")
        self.assertGreater(files["total_bytes"], 0)
        self.assertEqual((self.root / "copy").read_bytes(), (self.root / "payload").read_bytes())
        self.assertEqual(skip["kind"], "oci-delta")
        self.assertEqual(skip["image"], "fixture:1")
        self.assertEqual(skip["target"], "example.invalid")
        self.assertEqual(skip["destination"], "cache")
        self.assertEqual((skip["sent_bytes"], skip["received_bytes"], skip["total_bytes"]), (0, 0, 0))
        self.assertEqual(skip["measurement"], "skipped")
        for record in (plain, replay, mismatch, wrong_target, failed):
            self.assertEqual(record["measurement"], "unavailable")
            self.assertIsNone(record["total_bytes"])
        self.assertEqual([r["report_index"] for r in self.entries()], list(range(1, 8)))
        self.assertTrue(all(r["status"] == "FAILED" and r["exit_code"] == 7 for r in self.entries()))
        self.assertNotIn("devtool_transfer_receipt", self.journal.read_text())
        # A previously forwarded genuine report cannot be used in a new step.
        body = {"commands": {"deploy.api": [sys.executable, "-c",
                    "from pathlib import Path; print('DEVTOOL_TRANSFER {\\\"module\\\":\\\"old\\\"}'); print(Path('forwarded.json').read_text())"]}}
        self.assertEqual(self.run_plan(self.plan(body, "deploy.api", settings))[0], 0)
        self.assertEqual(self.entries()[-1]["measurement"], "unavailable")

    def test_label_cannot_claim_skip_or_outcome(self):
        capture = RsyncReports(10, {"kind": "deployment"})
        for bad in ('{"module":"api","measurement":"skipped"}',
                    '{"module":"api","already_present":true}',
                    '{"module":"api","status":"SUCCEEDED"}'):
            capture.line("DEVTOOL_TRANSFER " + bad)
        capture.line('{"transport":"oci-delta","image":"fixture:1","already_present":true}')
        self.assertEqual(list(capture.finish()), [])
