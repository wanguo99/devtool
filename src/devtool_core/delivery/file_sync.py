"""Transfer packages to a remote project and manage declared relative links."""
from collections import Counter
import hashlib
import posixpath
from pathlib import PurePosixPath
import shlex
import subprocess
import tarfile

from ..model import DevtoolError
from ..runtime import external_environment
from ..runtime.output import physical


def run_script(run, script, *, data):
    # SSH passes commands through the account's shell. In zsh, path aliases PATH.
    return run("/bin/sh -c " + shlex.quote(script), data=data)


def require_files(run, plan):
    if not plan.requires_files:
        return
    root = plan.settings["data_root"]
    required = {f"{root}/{path}": task for path, task in plan.requires_files.items()}
    rows = []
    for path in plan.requires_files:
        source = plan.required_links.get(path)
        expected = posixpath.relpath(source, posixpath.dirname(path) or ".") if source else "-"
        rows.append(f"{root}/{path} {root}/{source or path} {expected}\n")
    result = run_script(run, """while read -r file source expected; do
        if ! test -f "$file" || ! test -r "$file" || test "$(realpath -e -- "$file")" != "$source" ||
           test "$(realpath -e -- "$(dirname "$file")")" != "$(dirname "$file")" ||
           { test "$expected" != - && test "$(readlink -- "$file")" != "$expected"; }; then
            echo "$file"
        fi
    done""", data="".join(rows))
    missing = result.stdout.splitlines()
    if result.returncode or not set(missing).issubset(required):
        raise DevtoolError("cannot check required files")
    if missing:
        details = [f"{path} (run ./devtool deploy install {required[path]} to restore missing files "
                   f"or deploy update {required[path]} to switch)" for path in missing]
        raise DevtoolError(f"{plan.settings['project']}: missing or unreadable files: " + ", ".join(details))


def ensure_directories(run, directories):
    if not directories:
        return
    result = run_script(run, '''set -eu
        umask 077
        while IFS= read -r dir; do
            test "$(realpath -m -- "$dir")" = "$dir"
            mkdir -p -- "$dir"
        done''', data="".join(str(path) + "\n" for path in sorted(directories)))
    if result.returncode:
        raise DevtoolError(f"cannot prepare data directories ({result.returncode})")


def prepare_mounts(run, plan):
    root = plan.settings.get("data_root")
    if root:
        ensure_directories(run, {v["source"] for service in plan.document["services"].values()
                                 for v in service.get("volumes", []) if isinstance(v, dict)
                                 and PurePosixPath(v["source"]).is_relative_to(root)})


def inventory(path, provides, entries):
    """Reject unsafe archive paths and implicit directory/file collisions."""
    if not path.is_file():
        raise DevtoolError(f"missing package {path}")
    try:
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        with tarfile.open(path, "r:gz") as archive:
            seen = set()
            for item in archive:
                name = item.name
                member = PurePosixPath(name)
                if (not (item.isfile() or item.isdir()) or name in seen
                        or name != str(member) or ".." in member.parts
                        or not (name + ("/" if item.isdir() else "")).startswith(tuple(provides))
                        or any(ord(char) < 32 for char in name)):
                    raise DevtoolError(f"unsafe package member in {path}")
                seen.add(name)
                for parent in reversed(member.parents[:-1]):
                    if entries.setdefault(str(parent), "d") != "d":
                        raise DevtoolError(f"file used as directory in {path}")
                if name in entries and (entries[name] != "d" or not item.isdir()):
                    raise DevtoolError(f"conflicting package entries in {path}")
                entries[name] = "d" if item.isdir() else "f"
            if not seen:
                raise DevtoolError(f"empty package {path}")
        return digest
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise DevtoolError(f"invalid package {path}") from exc


def check_paths(run, root, entries, *, snapshot=False):
    # Collect only content hashes in inventory order, never file contents.
    result = run_script(run, f"snapshot={int(snapshot)}\n" + '''set -eu
        while IFS= read -r entry; do
            path=${entry#?}
            test ! -L "$path"
            test "$(realpath -m -- "$path")" = "$path"
            if test -e "$path"; then
                case "$entry" in
                    d*) test -d "$path" && test -x "$path" || exit 1 ;;
                    f*) test -f "$path" && test -r "$path" || exit 1 ;;
                esac
            fi
            if test "$snapshot" = 1; then
                case "$entry" in
                    f*) if test -f "$path"; then
                            digest=$(sha256sum < "$path")
                            echo "${digest%% *}"
                        else
                            echo -
                        fi ;;
                esac
            fi
        done''', data="".join(f"{kind}{root}/{path}\n" for path, kind in entries.items()))
    if result.returncode:
        raise DevtoolError(f"unsafe or conflicting destination under {root} ({result.returncode})")
    if snapshot:
        hashes = result.stdout.splitlines()
        if len(hashes) != sum(kind == "f" for kind in entries.values()):
            raise DevtoolError(f"cannot inventory files under {root}")
        return hashes


def links(run, root, row, action):
    counts = Counter()
    if not row["links"]:
        return counts
    records = []
    for dst, src in row["links"].items():
        target = posixpath.relpath(src, posixpath.dirname(dst) or ".")
        prefix = next(folder for folder in row["provides"] if src.startswith(folder))
        records.append(f"{root}/{dst} {root}/{src} {target} {root}/{prefix}\n")
    result = run_script(run, f"action={action}\n" + '''
        set -eu
        while read -r dst src target prefix; do
            parent=$(dirname -- "$dst")
            test "$(realpath -m -- "$parent")" = "$parent"
            test ! -e "$dst" || test -L "$dst"
            if test "$action" = check && test -L "$dst"; then
                case "$(readlink -- "$dst")" in /*) exit 1 ;; esac
                case "$(realpath -m -- "$dst")" in "$prefix"*) ;; *) exit 1 ;; esac
            fi
            case "$action" in
                clean) if test -L "$dst"; then rm -f -- "$dst"; echo removed; fi ;;
                check) true ;;
                *)
                    test -f "$src" && test -r "$src" || exit 1
                    test "$(realpath -e -- "$src")" = "$src"
                    change=created
                    if test -L "$dst"; then
                        if test "$(readlink -- "$dst")" = "$target"; then
                            echo kept
                            continue
                        elif test "$action" = install && test -f "$dst"; then
                            echo "kept $dst"
                            continue
                        fi
                        change=switched
                    fi
                    mkdir -p -- "$parent"
                    tmp=$(mktemp -d "$parent/.link-XXXXXXXX")
                    trap 'rm -f "$tmp/link"; rmdir "$tmp"' EXIT
                    ln -s -- "$target" "$tmp/link"
                    mv -Tf -- "$tmp/link" "$dst"
                    rmdir "$tmp"
                    trap - EXIT
                    echo "$change"
                    ;;
            esac
        done''', data="".join(records))
    if result.returncode:
        raise DevtoolError(f"unsafe or unavailable file task links under {root}")
    for record in result.stdout.splitlines():
        change, _, path = record.partition(" ")
        counts[change] += 1
        if change == "kept" and path:
            print(f"保留已有链接 {path}，请显式更新配置以切换入口。", flush=True)
    return counts


def sync_files(run, plan, image_root, action, invoke):
    root, control = plan.settings["data_root"], plan.settings["root"]
    for task, row in plan.file_tasks.items():
        entries, transfers = {}, []
        packages = {dst: "f" for _, dst in row["files"]}
        if action != "clean":
            for src, dst in row["files"]:
                path = physical(image_root / src)
                if row["format"] == "plain":
                    if not path.is_file():
                        raise DevtoolError(f"missing file {path}")
                    with path.open("rb") as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    entries[dst] = "f"
                else:
                    digest = inventory(path, row["provides"], entries)
                transfers.append((path, f"{control}/{dst}", digest))
            for name in row["links"].values():
                if entries.get(name) != "f":
                    raise DevtoolError(f"{task}: missing package link source {name}")
        ensure_directories(run, {root, control} | {posixpath.dirname(dest) for _, dest, _ in transfers})
        check_paths(run, control, packages)
        if action == "clean":
            check_paths(run, root, {folder[:-1]: "d" for folder in row["provides"]})
            paths = [f"{root}/{name}" for name in (*row["provides"], *row["links"])]
            print(f"[清理] {task}  {'、'.join(paths)}", flush=True)
        else:
            before = check_paths(run, root, entries, snapshot=True)
        links(run, root, row, "check")
        for path, dest, digest in transfers:
            cmd = ["rsync", "--checksum", "--chmod=F600", "--protect-args", "-e", shlex.join(run.ssh[:-2]),
                   "--", str(path), f"{run.ssh[-1]}:{dest}"]
            result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                                    env=external_environment())
            if result.returncode or run("sha256sum --check --status -", data=f"{digest}  {dest}\n").returncode:
                raise DevtoolError(f"{task}: package sync or checksum failed")
        code = invoke(run, plan, row["commands"][action], DATA_ROOT=root, ACTION=action, TASK=task)
        verb = {"install": "安装", "update": "更新", "clean": "清理"}[action]
        if code:
            print(f"[失败] {task} {verb}（退出码 {code}）", flush=True)
            return code
        if action == "clean":
            changes = links(run, root, row, action)
            print(f"[成功] {task}  已执行清理，移除软链接 {changes['removed']} 个", flush=True)
            continue
        after = check_paths(run, root, entries, snapshot=True)
        added = kept = replaced = missing = 0
        for old, new in zip(before, after):
            if new == "-":
                missing += 1
            elif old == "-":
                added += 1
            elif old == new:
                kept += 1
            else:
                replaced += 1
        if missing and row["format"] == "plain":
            raise DevtoolError(f"{task}: {missing} files missing after {action}")
        changes = links(run, root, row, action)
        summary = f"文件新增 {added}，保留 {kept}，覆盖 {replaced}"
        if missing:
            summary += f"，未落盘 {missing}"
        if row["links"]:
            summary += (f"；软链接新增 {changes['created']}，保留 {changes['kept']}，"
                        f"切换 {changes['switched']}")
        print(f"[成功] {task}  {summary}", flush=True)
        if not plan.services and (added or replaced or changes["created"] or changes["switched"]):
            print("配置内容或入口已变更，请手动重启受影响的运行中服务。", flush=True)
    return 0
