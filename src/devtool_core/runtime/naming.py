"""Stable origin-account naming, independent of Docker or project policy."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat

from ..model import DevtoolError, Project, Target

OWNER_PATH = Path(".devtool-bootstrap/owner.json")
HEX = re.compile(r"[0-9a-f]{64}\Z")


def user_key(name: str) -> str:
    """Keep ordinary Linux usernames; normalize unusual names without collisions."""
    if not isinstance(name, str) or not name or len(name) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise DevtoolError("invalid local account name")
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", name):
        return name
    label = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:23].rstrip("-") or "user"
    return label + "-" + hashlib.sha256(name.encode()).hexdigest()[:8]


@dataclass(frozen=True)
class Origin:
    local_user: str
    local_user_key: str
    workspace_id: str = ""

    def receipt(self):
        if not HEX.fullmatch(self.workspace_id):
            raise DevtoolError("invalid prepared workspace identity")
        return {"schema": 1, "local_user": self.local_user, "local_user_key": self.local_user_key,
                "workspace_id": self.workspace_id}

    def labels(self):
        values = {"org.devtool.local-user": self.local_user, "org.devtool.local-user-key": self.local_user_key}
        if self.workspace_id:
            values["org.devtool.workspace-id"] = self.workspace_id
        return values


def local_origin():
    uid = os.getuid()
    try:
        name = pwd.getpwuid(uid).pw_name
    except KeyError:
        # A numeric container user may have no passwd entry. Do not trust USER
        # or LOGNAME, which can describe an unrelated login.
        name = "uid-" + str(uid)
    return Origin(name, user_key(name))


def project_origin(root: Path):
    """Prefer the persisted origin of an explicitly prepared remote workspace."""
    path = root / OWNER_PATH
    if not path.exists() and not path.is_symlink():
        return local_origin()
    parent = path.parent.lstat()
    info = path.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or not stat.S_ISREG(info.st_mode) or
            parent.st_uid != os.getuid() or info.st_uid != os.getuid() or
            parent.st_mode & 0o077 or info.st_mode & 0o077):
        raise DevtoolError("unsafe remote workspace ownership receipt: " + str(path))
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise DevtoolError("invalid remote workspace ownership receipt: " + str(path)) from exc
    if (not isinstance(doc, dict) or set(doc) != {"schema", "local_user", "local_user_key", "workspace_id"} or
            type(doc["schema"]) is not int or doc["schema"] != 1 or
            doc["local_user_key"] != user_key(doc["local_user"]) or
            not isinstance(doc["workspace_id"], str) or not HEX.fullmatch(doc["workspace_id"])):
        raise DevtoolError("invalid remote workspace ownership receipt: " + str(path))
    return Origin(doc["local_user"], doc["local_user_key"], doc["workspace_id"])


def origin_seed(root: Path, host: str, port: int, origin: Origin):
    material = [str(root.resolve()), socket.gethostname(), host, str(port), origin.local_user]
    return json.dumps(material, ensure_ascii=True, separators=(",", ":")).encode()


def workspace_origin(root: Path, target: Target, origin: Origin):
    seed = origin_seed(root, target.host, target.port, origin)
    workspace_id = hashlib.sha256(seed + b"\0" + target.workdir.encode()).hexdigest()
    return Origin(origin.local_user, origin.local_user_key, workspace_id)


def scoped_prefixes(prefixes, origin: Origin):
    return {name: value + "-" + origin.local_user_key for name, value in prefixes.items() if name != "workdir"}


def project_naming_environment(project: Project):
    # Keep ordinary projects without configured prefixes or a prepared-workspace
    # receipt independent of account naming and leave their plans unchanged.
    receipt = project.root / OWNER_PATH
    if not project.prefixes and not receipt.exists() and not receipt.is_symlink():
        return {}
    origin = project_origin(project.root)
    env = project.prefix_environment()
    env.update({"DEVTOOL_LOCAL_USER": origin.local_user, "DEVTOOL_LOCAL_USER_KEY": origin.local_user_key})
    env.update({"DEVTOOL_USER_PREFIX_" + name.upper(): value for name, value in scoped_prefixes(project.prefixes, origin).items()})
    if origin.workspace_id:
        env["DEVTOOL_WORKSPACE_ID"] = origin.workspace_id
    return env
