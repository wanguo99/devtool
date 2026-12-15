"""Publish missing files under a shared data root without changing existing files."""
import os
from pathlib import Path, PurePosixPath
import shlex
import subprocess

from ..model import DevtoolError
from ..runtime import external_environment
from ..runtime.output import physical


def require_files(run, plan):
    if not plan.requires_files:
        return
    root = plan.settings["data_root"]
    required = {f"{root}/{path}": task for path, task in plan.requires_files.items()}
    result = run('''while IFS= read -r file; do
        if ! test -f "$file" || ! test -r "$file" || test "$(realpath -e -- "$file")" != "$file"; then
            printf '%s\\n' "$file"
        fi
    done''', data="".join(path + "\n" for path in required))
    missing = result.stdout.splitlines()
    if result.returncode or not set(missing).issubset(required):
        raise DevtoolError("cannot check required files")
    if missing:
        details = [f"{path} (run ./devtool deploy update {required[path]})" for path in missing]
        raise DevtoolError(f"{plan.settings['project']}: missing or unreadable files: " + ", ".join(details))


def ensure_directories(run, directories):
    if not directories:
        return
    result = run('''set -eu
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


def inventory(source, dest):
    """Validate sources and record expected types in parent-first order."""
    if "\n" in source.name or "\r" in source.name or source.is_symlink() or not os.access(source, os.R_OK):
        raise DevtoolError(f"invalid or unreadable file source {source}")
    if source.is_dir():
        yield f"d{dest}\n"
        for child in source.iterdir():
            yield from inventory(child, dest / child.name)
    elif source.is_file():
        yield f"f{dest}\n"
    else:
        raise DevtoolError(f"unsupported file source {source}")


def sync_files(run, plan, target_root):
    root = PurePosixPath(plan.settings["data_root"])
    # Check every mapped path, including nested links and file/directory
    # conflicts. --ignore-existing alone can still replace a directory link.
    entries, directories, transfers = [], set(), []
    for task, mappings in plan.file_tasks.items():
        for src, dst in mappings:
            source, dest = physical(target_root / src), root / dst
            if not source.exists() or source.is_dir() != src.endswith("/"):
                raise DevtoolError(f"{task}: missing or invalid target {src}")
            directories.add(dest.parent)
            entries.extend(inventory(source, dest))
            transfers.append((task, f"{target_root}/{src}", f"{root}/{dst}"))
    ensure_directories(run, directories)
    result = run('''set -eu
        while IFS= read -r entry; do
            path=${entry#?}
            test ! -L "$path"
            if test -e "$path"; then
                case "$entry" in
                    d*) test -d "$path" && test -x "$path" || exit 1 ;;
                    f*) test -f "$path" && test -r "$path" || exit 1 ;;
                esac
            fi
        done''', data="".join(entries))
    if result.returncode:
        raise DevtoolError(f"unsafe or conflicting destination under {root} ({result.returncode})")

    for task, src, dst in transfers:
        cmd = ["rsync", "--recursive", "--ignore-existing", "--protect-args", "--out-format=%i",
               "-e", shlex.join(run.ssh[:-2]), "--", src, f"{run.ssh[-1]}:{dst}"]
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                errors="replace", env=external_environment())
        if result.returncode:
            raise DevtoolError(f"{task}: file rsync failed ({result.returncode})")
        added = sum(line.startswith("<f") for line in result.stdout.splitlines())
        result_text = f"新增 {added} 个文件" if added else "无需新增"
        print(f"{task:<16}  {result_text}    {dst}", flush=True)
