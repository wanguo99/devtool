"""Decode the optional project-local transfer history settings."""
from pathlib import Path
import sys

from ..model import DevtoolError, TransferHistory, text
from .schema import fields
from ..runtime.output import output_root


def parse_transfer_history(data, root: Path):
    defaults = TransferHistory()
    value = fields(data.get("transfer_history", {}), {"enabled", "path", "max_records"}, "transfer_history")
    enabled = value.get("enabled", defaults.enabled)
    maximum = value.get("max_records", defaults.max_records)
    if type(enabled) is not bool:
        raise DevtoolError("transfer_history.enabled must be a boolean")
    if type(maximum) is not int or not 1 <= maximum <= sys.maxsize:
        raise DevtoolError("transfer_history.max_records must be a positive integer within the platform range")
    try:
        path = Path(text(value.get("path", str(output_root(root) / "state" / "transfer-history.jsonl")), "transfer_history.path")).expanduser()
    except RuntimeError as exc:
        raise DevtoolError("transfer_history.path has an unknown home directory") from exc
    # Keep the final path component unresolved so the writer can reject symlinks.
    path = root / path
    if path == root or path.name in ("", ".."):
        raise DevtoolError("transfer_history.path must name a file")
    return TransferHistory(enabled, path, maximum)
