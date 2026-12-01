"""Correlate a shared helper's verified result with its enclosing step.

Configured commands run as the same user, not in a security sandbox. A
step-private receipt distinguishes helper results from descriptive output and
prevents accidental replay or misattribution across steps.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

RECEIPT_ENV = "DEVTOOL_TRANSFER_RECEIPTS"
RECEIPT_KEY = "devtool_transfer_receipt"
RECEIPT_ID = re.compile(r"[0-9a-f]{32}\Z")
IDENTITY = re.compile(r"sha256:[0-9a-f]{64} [A-Za-z0-9_/-]+\Z")
LIMIT = 16 * 1024


def publish_skip(report, *, target, destination):
    """Attach a receipt to the existing one-line JSON result if requested."""
    from uuid import uuid4
    directory = os.environ.get(RECEIPT_ENV)
    if not directory:
        return report
    receipt = uuid4().hex
    value = {**report, "target": target.name, "host": target.host,
             "destination": destination, "port": target.port, RECEIPT_KEY: receipt}
    payload = json.dumps(value, ensure_ascii=False).encode()
    if len(payload) > LIMIT:
        print("[devtool] OCI skip receipt exceeds size limit; counts unavailable", file=sys.stderr, flush=True)
        return report
    temporary = None
    try:
        root = Path(directory)
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError("unsafe receipt directory")
        fd, temporary = tempfile.mkstemp(prefix=".receipt-", dir=root)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
        os.replace(temporary, root / receipt)
    except OSError:
        # Failure to account for a skip must not fail image delivery.
        print("[devtool] OCI skip receipt unavailable; counts unavailable", file=sys.stderr, flush=True)
        return report
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass
    return {**report, RECEIPT_KEY: receipt}


def read_skip(directory, output):
    """Read and correlate one step-local helper receipt, once per consumer."""
    receipt = output.get(RECEIPT_KEY)
    if directory is None or not isinstance(receipt, str) or not RECEIPT_ID.fullmatch(receipt):
        return None
    try:
        fd = os.open(Path(directory) / receipt, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > LIMIT):
                return None
            value = json.loads(stream.read(LIMIT + 1))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(value, dict) or set(value) != {
            "transport", "image", "identity", "already_present", "target", "host", "destination", "port", RECEIPT_KEY}:
        return None
    if (value["transport"] != "oci-delta" or value["already_present"] is not True
            or value[RECEIPT_KEY] != receipt
            or not all(isinstance(value[key], str) and value[key] for key in
                       ("image", "identity", "target", "host", "destination"))
            or type(value["port"]) is not int or not 1 <= value["port"] <= 65535
            or not IDENTITY.fullmatch(value["identity"])
            or any(output.get(key) != value[key] for key in
                   ("transport", "image", "identity", "already_present", RECEIPT_KEY))
            or output.get("already_present") is not True):
        return None
    try:
        (Path(directory) / receipt).unlink()
    except OSError:
        return None
    return value
