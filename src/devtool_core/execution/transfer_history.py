"""Observe rsync reports and keep a bounded, private JSON Lines journal."""
from __future__ import annotations

from collections import deque
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from ..model import DevtoolError


SUMMARY = re.compile(r"sent (\S+) bytes\s+received (\S+) bytes\s+\S+ bytes/sec")
NUMBER = re.compile(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)")
LABEL_PREFIX = "DEVTOOL_TRANSFER "
LABEL_FIELDS = {"module", "sources", "destination", "direction", "target", "image"}
FIELDS = {
    "Total bytes sent": "sent_bytes",
    "Total bytes received": "received_bytes",
    "Number of regular files transferred": "files_transferred",
    "Number of files transferred": "files_transferred",
    "Total transferred file size": "transferred_file_bytes",
    "Literal data": "literal_bytes",
    "Matched data": "matched_bytes",
}


def exact_number(value):
    # Never pretend that human-rounded K/M/G values are exact byte counts.
    value = value.removesuffix(" bytes")
    digits = value.replace(",", "")
    return int(digits) if len(digits) <= 20 and NUMBER.fullmatch(value) else None


def transfer_labels(line):
    """Accept only descriptive metadata, never counters, commands or status."""
    try:
        labels = json.loads(line.removeprefix(LABEL_PREFIX))
    except (ValueError, RecursionError):
        return None
    if not isinstance(labels, dict) or not labels or set(labels) - LABEL_FIELDS:
        return None

    def valid_text(value):
        return isinstance(value, str) and bool(value) and not any(c in value for c in "\0\r\n")

    for key, value in labels.items():
        if key == "sources":
            if not isinstance(value, list) or not value or not all(valid_text(item) for item in value):
                return None
        elif not valid_text(value):
            return None
        elif key == "direction" and value not in ("send", "receive", "local"):
            return None
    from ..runtime.rsync import endpoint
    if "sources" in labels:
        labels["sources"] = [endpoint(path) for path in labels["sources"]]
    if "destination" in labels:
        labels["destination"] = endpoint(labels["destination"])
    return labels


class RsyncReports:
    """Collect complete reports independent of the ordinary log byte limit."""
    def __init__(self, limit, info, receipt_dir=None, *, target="local"):
        self.reports = deque(maxlen=limit)
        self.info = info
        self.stats = None
        self.summary = False
        self.receipt_dir = receipt_dir
        self.target = target
        self.count = 0
        self.labels = {}

    def commit(self, dry_run=None, *, flush_unreported=False):
        complete = self.stats is not None and (
            self.summary or {"sent_bytes", "received_bytes"} <= self.stats.keys())
        if complete or (flush_unreported and self.labels):
            totals = self.stats or {}
            sent, received = totals.get("sent_bytes"), totals.get("received_bytes")
            exact = sent is not None and received is not None
            self.count += 1
            self.reports.append({
                **self.labels, **totals, "sent_bytes": sent, "received_bytes": received,
                "total_bytes": sent + received if exact else None,
                "measurement": "rsync" if exact else "unavailable",
                "report_index": self.count,
                "dry_run": self.info.get("dry_run") if dry_run is None else dry_run,
            })
            self.labels = {}
        self.stats = None
        self.summary = False

    def line(self, line):
        line = line.strip()
        if self.summary:
            if line.startswith("total size is "):
                self.commit("(DRY RUN)" in line or self.info.get("dry_run") is True)
                return
            self.commit()
        # Scripts can label the upcoming invocation without inventing a byte
        # count or changing the existing deployment step's exit status.
        if line.startswith(LABEL_PREFIX) and self.info.get("kind") in (None, "deployment"):
            self.commit(flush_unreported=True)
            self.labels = transfer_labels(line) or {}
            return
        if line.startswith("Number of files: "):
            self.commit()
            self.stats = {}
        elif self.stats is not None:
            key, _, value = line.partition(": ")
            if key in FIELDS:
                self.stats[FIELDS[key]] = exact_number(value)
        match = SUMMARY.fullmatch(line)
        if match:
            if self.stats is None:
                self.stats = {}
            for key, value in zip(("sent_bytes", "received_bytes"), match.groups()):
                if self.stats.get(key) is None:
                    self.stats[key] = exact_number(value)
            self.summary = True
        if line.startswith("{") and self.receipt_dir is not None:
            try:
                report = json.loads(line)
            except (ValueError, RecursionError):
                return
            if isinstance(report, dict):
                self.skip(report)

    def skip(self, output):
        from ..runtime.transfer_receipts import read_skip
        receipt = read_skip(self.receipt_dir, output)
        if receipt is None:
            return
        expected = {**self.info, **self.labels}
        targets = {receipt["target"], receipt["host"], receipt["host"].rsplit("@", 1)[-1]}
        if (expected.get("image", receipt["image"]) != receipt["image"]
                or self.info.get("host", receipt["host"]) != receipt["host"]
                or self.info.get("port", receipt["port"]) != receipt["port"]
                or self.info.get("destination", receipt["destination"]) != receipt["destination"]
                or self.labels.get("target", receipt["target"]) not in targets
                or expected.get("direction", "send") != "send"):
            return
        # A cached image result is not an rsync invocation and contributes
        # zero rsync protocol bytes. Keep any preceding complete report separate.
        if self.stats is not None:
            self.commit(flush_unreported=True)
        self.count += 1
        self.reports.append({**self.labels, "kind": "oci-delta",
                             "image": receipt["image"],
                             "target": self.labels.get("target", self.target if self.info.get("kind") == "oci-delta" else receipt["host"]),
                             "destination": self.labels.get("destination", receipt["destination"]),
                             "direction": "send", "measurement": "skipped",
                             "sent_bytes": 0, "received_bytes": 0, "total_bytes": 0,
                             "report_index": self.count, "dry_run": False})
        self.labels = {}

    def finish(self):
        self.commit(flush_unreported=True)
        return self.reports


def relevant(step):
    # No business arguments are parsed for project scripts or delegated actions.
    action = step.task.split(".", 1)[0]
    command = Path(step.argv[0]).name
    return (bool(step.transfer_info) or step.target_kind == "ssh"
            or command in ("ssh", "scp", "sftp")
            or (command == "docker" and len(step.argv) > 1 and step.argv[1] in ("push", "pull"))
            or (action == "deploy" and step.target_kind != "transfer"))


def records_for_step(plan, step, operation, current, capture):
    reports = capture.finish()
    if not reports and not relevant(step):
        return []
    command = Path(step.argv[0]).name
    default_kind = ("ssh" if step.target_kind == "ssh" else
                    command if command in ("ssh", "scp", "sftp") else "command")
    kind = step.transfer_info.get("kind", default_kind)
    if reports:
        if kind in ("command", "deployment", "ssh"):
            kind = "rsync"
    else:
        reports = [{
            "measurement": "unavailable",
            "sent_bytes": None,
            "received_bytes": None,
            "total_bytes": None,
            "dry_run": step.transfer_info.get("dry_run"),
        }]
    status = current["status"]
    if step.target_kind == "ssh" and current["exit_code"] == 255:
        status = "INTERRUPTED_UNKNOWN"
    return [{
        "schema": 1, "project": plan.project, "operation_id": operation,
        "requested": plan.requested, "task": step.task, "step": step.index,
        "phase": current["phase"], "target": step.target, "target_kind": step.target_kind,
        "started_at": current["started_at"], "finished_at": current["finished_at"],
        "status": status, "exit_code": current["exit_code"],
        **step.transfer_info, "kind": kind,
        **({"interruption": current["interruption"]} if "interruption" in current else {}),
        **report,
    } for report in reports]


def open_owned(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise DevtoolError("transfer history and lock must be owned regular files")
        return fd
    except BaseException:
        os.close(fd)
        raise


def append_records(path, limit, records):
    """Serialize writers on a stable sidecar; publish only complete journals."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = path.with_name(path.name + ".lock")
    with os.fdopen(open_owned(lock, os.O_RDWR | os.O_CREAT), "a+") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        recent = deque(maxlen=limit)
        try:
            fd = open_owned(path, os.O_RDONLY)
        except FileNotFoundError:
            pass
        else:
            with os.fdopen(fd, encoding="utf-8") as stream:
                for line in stream:
                    item = json.loads(line)
                    if (not isinstance(item, dict) or item.get("schema") != 1
                            or not isinstance(item.get("operation_id"), str)
                            or not isinstance(item.get("measurement"), str)):
                        raise DevtoolError("not a transfer history record; existing file left unchanged")
                    recent.append(item)
        recent.extend(records)
        fd, temporary = tempfile.mkstemp(prefix=".transfer-history-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                for item in recent:
                    stream.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
