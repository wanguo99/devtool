"""Prepare a persistent SSH workspace and install only its verified engine."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shlex
import subprocess
import sys

from ..model import DevtoolError, Target
from . import frozen, run_checked
from .targets import absolute_remote, ssh_base
from .naming import Origin, origin_seed, project_origin, workspace_origin

ARCHITECTURES = {"x86_64": 62, "aarch64": 183}

# The target need not have Python or an installed Devtool. This installer is
# executed only by an explicit prepare operation, never by planning/status.
# A private lock and receipt protect the one managed file. Existing unrelated
# files and project configuration are not included in the operation.
INSTALLER = r'''set -eu
workdir=$1
shared=$2
userdir=$3
expected=$4
phase=$5
origin=$6
reject_git=${7:-no}
umask 077
fail() { printf '%s\n' "devtool remote: $*" >&2; exit 1; }
check_path() {
    path=$1; create=$2; current=
    old_ifs=$IFS; IFS=/; set -f
    for part in ${path#/}; do
        current=$current/$part
        [ ! -L "$current" ] || fail "symlink directory: $current"
        if [ ! -e "$current" ]; then
            [ "$create" = yes ] || fail "prepare shared directory first: $current"
            mkdir -m 700 -- "$current" || [ -d "$current" ] || fail "cannot create $current"
        fi
        [ -d "$current" ] && [ ! -L "$current" ] || fail "not an ordinary directory: $current"
    done
    IFS=$old_ifs
}
owned_dir() {
    [ "$(stat -c %u -- "$1")" = "$(id -u)" ] || fail "directory not owned by SSH user: $1"
    [ "$((0$(stat -c %a -- "$1") & $2))" -eq 0 ] || fail "unsafe permissions: $1"
}
if [ -n "$shared" ]; then
    check_path "$shared" no
    if [ "$((0$(stat -c %a -- "$shared") & 022))" -ne 0 ]; then
        [ -k "$shared" ] || fail "shared directory must use sticky bit: $shared"
    fi
    check_path "$userdir" yes
    owned_dir "$userdir" 077
fi
check_path "$workdir" yes
owned_dir "$workdir" 022
if [ "$reject_git" = yes ] && { [ -e "$workdir/.git" ] || [ -L "$workdir/.git" ]; }; then
    fail "deployment preparation refuses an existing Git workspace"
fi
state=$workdir/.devtool-bootstrap
check_path "$state" yes
owned_dir "$state" 077
lock=$state/lock
[ ! -L "$lock" ] && { [ ! -e "$lock" ] || [ -f "$lock" ]; } || fail "invalid install lock"
exec 9>>"$lock"
flock -x 9
receipt=$state/sha256
owner=$state/owner.json
old_owner=
if [ -e "$owner" ] || [ -L "$owner" ]; then
    [ -f "$owner" ] && [ ! -L "$owner" ] || fail "invalid workspace ownership receipt"
    [ "$(stat -c %u -- "$owner")" = "$(id -u)" ] || fail "workspace receipt owner differs"
    [ "$((0$(stat -c %a -- "$owner") & 077))" -eq 0 ] || fail "unsafe workspace receipt permissions"
    old_owner=$(cat -- "$owner")
    [ "$old_owner" = "$origin" ] || fail "workdir belongs to a different local origin; refusing to overwrite"
fi
engine=$workdir/devtool
engine_tmp=; receipt_tmp=; owner_tmp=
cleanup() {
    [ -z "$engine_tmp" ] || rm -f -- "$engine_tmp"
    [ -z "$receipt_tmp" ] || rm -f -- "$receipt_tmp"
    [ -z "$owner_tmp" ] || rm -f -- "$owner_tmp"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
publish_owner() {
    if [ -z "$old_owner" ]; then
        owner_tmp=$(mktemp "$state/owner.XXXXXX")
        printf '%s\n' "$origin" > "$owner_tmp"
        mv -f -- "$owner_tmp" "$owner"
        owner_tmp=
    fi
}
hash_file() { sha256sum -- "$1" | cut -d ' ' -f 1; }
old=
if [ -e "$receipt" ] || [ -L "$receipt" ]; then
    [ -f "$receipt" ] && [ ! -L "$receipt" ] || fail "invalid engine receipt"
    old=$(cat -- "$receipt")
    case $old in *[!0-9a-f]*|'') fail "invalid engine receipt";; esac
    [ "${#old}" -eq 64 ] || fail "invalid engine receipt"
fi
if [ -e "$engine" ] || [ -L "$engine" ]; then
    [ -f "$engine" ] && [ ! -L "$engine" ] && [ -x "$engine" ] || fail "invalid existing Devtool executable"
    [ "$((0$(stat -c %a -- "$engine") & 022))" -eq 0 ] || fail "unsafe existing engine permissions"
    actual=$(hash_file "$engine")
    if [ -n "$old" ] && [ "$actual" != "$old" ]; then
        fail "managed Devtool was modified; refusing to overwrite"
    fi
    if [ "$actual" = "$expected" ]; then
        if [ "$phase" = install ]; then cat >/dev/null; fi
        "$engine" --version >/dev/null || fail "existing Devtool cannot run on target"
        if [ -z "$old_owner" ]; then publish_owner; sync -f "$workdir"; fi
        printf 'reused\n'; exit 0
    fi
    [ -n "$old" ] || fail "unmanaged Devtool differs; refusing to overwrite"
fi
if [ "$phase" = probe ]; then printf 'upload\n'; exit 0; fi
[ "$phase" = install ] || fail "invalid install phase"
engine_tmp=$(mktemp "$state/engine.XXXXXX")
cat > "$engine_tmp"
[ "$(hash_file "$engine_tmp")" = "$expected" ] || fail "transferred engine SHA-256 differs"
chmod 755 "$engine_tmp"
"$engine_tmp" --version >/dev/null || fail "uploaded Devtool cannot run on target"
receipt_tmp=$(mktemp "$state/receipt.XXXXXX")
printf '%s\n' "$expected" > "$receipt_tmp"
# Only replace an absent or previously verified managed executable. The lock
# spans the comparison and publication. A crash between the two renames is
# detected on the next attempt (refuse rather than overwrite unknown bytes).
mv -f -- "$engine_tmp" "$engine"
engine_tmp=
mv -f -- "$receipt_tmp" "$receipt"
receipt_tmp=
publish_owner
sync -f "$workdir"
printf 'installed\n'
'''


def workspace_target(root: Path, host: str, port: int, identity: str, workdir: str | None, prefix: str,
                     origin: Origin | None = None):
    """Resolve a stable target without contacting SSH or changing local files."""
    root = root.resolve()
    if workdir is None:
        origin = origin or project_origin(root)
        shared = absolute_remote(str(PurePosixPath(prefix) / "devtool-workdir"))
        userdir = str(PurePosixPath(shared) / origin.local_user_key)
        key = hashlib.sha256(origin_seed(root, host, port, origin)).hexdigest()[:16]
        workdir = str(PurePosixPath(userdir) / ("workdir-" + key))
    else:
        shared = userdir = ""
    if identity:
        identity = str((root / Path(identity).expanduser()).resolve())
    target = Target("remote-prepare", "ssh", absolute_remote(workdir), host, port, identity)
    ssh_base(target)  # validate host and port even for a read-only plan
    return target, shared, userdir


def engine_bytes(root: Path, architecture: str, distribution: Path | None = None):
    if architecture not in ARCHITECTURES:
        raise DevtoolError("unsupported remote Linux architecture: " + architecture)
    if distribution is None and frozen():
        executable = Path(sys.executable).resolve()
        if executable.parent.name in {"linux-" + arch for arch in ARCHITECTURES}:
            distribution = executable.parent.parent
        elif os.uname().machine == architecture:
            data = executable.read_bytes()
            validate_elf(data, architecture)
            return data, hashlib.sha256(data).hexdigest()
        else:
            raise DevtoolError("cross-architecture upload requires --distribution with the matching release")
    distribution = distribution or root / "dist"
    entry = distribution / ("linux-" + architecture)
    executable = entry / "devtool"
    checksum = entry / "devtool.sha256"
    if not executable.is_file() or not checksum.is_file():
        raise DevtoolError(f"matching Devtool release and checksum required: {entry}; use --distribution")
    data = executable.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    fields = checksum.read_text(encoding="ascii").split()
    if len(fields) != 2 or fields[0] != digest or fields[1] not in ("devtool", "*devtool"):
        raise DevtoolError("Devtool release SHA-256 mismatch: " + str(executable))
    validate_elf(data, architecture)
    return data, digest


def validate_elf(data: bytes, architecture: str):
    if (len(data) < 64 or data[:7] != b"\x7fELF\x02\x01\x01" or
            int.from_bytes(data[16:18], "little") not in (2, 3) or
            int.from_bytes(data[18:20], "little") != ARCHITECTURES[architecture]):
        raise DevtoolError("Devtool release ELF architecture does not match remote " + architecture)


def ssh_run(target, argv, **kwargs):
    # Do not cd into the workdir: it may not exist yet.
    return run_checked([*ssh_base(target), "--", target.host, shlex.join(argv)], stdout=subprocess.PIPE, **kwargs)


def prepare(root: Path, target: Target, shared: str, userdir: str, distribution: Path | None,
            owner: Origin | None = None, *, reject_git=False):
    owner = owner or workspace_origin(root, target, project_origin(root))
    receipt = json.dumps(owner.receipt(), sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    result = ssh_run(target, ["sh", "-c", "uname -s; uname -m"], stdin=subprocess.DEVNULL)
    lines = result.stdout.decode("ascii").splitlines()
    if len(lines) != 2 or lines[0] != "Linux" or lines[1] not in ARCHITECTURES:
        raise DevtoolError("expected a supported Linux x86_64 or aarch64 SSH target")
    architecture = lines[1]
    # Validate the local release before creating any directories on the target.
    data, digest = engine_bytes(root, architecture, distribution)
    command = ["sh", "-c", INSTALLER, "devtool-prepare", target.workdir, shared, userdir, digest]
    decision = ssh_run(target, [*command, "probe", receipt, "yes" if reject_git else "no"], stdin=subprocess.DEVNULL).stdout.decode("ascii").strip()
    if decision == "upload":
        decision = ssh_run(target, [*command, "install", receipt, "yes" if reject_git else "no"], input=data).stdout.decode("ascii").strip()
    if decision not in ("installed", "reused"):
        raise DevtoolError("unexpected remote Devtool preparation result")
    return {"status": decision, "architecture": architecture, "sha256": digest}
