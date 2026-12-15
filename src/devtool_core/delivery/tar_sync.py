"""Transfer selected tar files over the SSH session used for deployment."""
import hashlib
from pathlib import Path
import shlex
import subprocess

from ..model import DevtoolError, ID
from ..runtime import external_environment


# Docker save orders blobs by hash. Write a separate file so reordered blobs
# remain usable. A short partial needs the old matching tail on the next try.
_PREPARE = """
set -eu
test ! -L image
mkdir -p image
cd image
test ! -L .partial
mkdir -p .partial
while read -r digest name; do
    test ! -L "$name"
    test ! -L ".partial/$name"
    if test -f "$name"; then
        if echo "$digest  $name" | sha256sum --check --status -; then
            continue
        fi
        if test -f ".partial/$name"; then
            offset=$(stat -c %s ".partial/$name")
            tail -c "+$((offset + 1))" "$name" >> ".partial/$name"
        fi
    fi
    echo "$name"
done
"""


def size_text(count):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if count < 1024 or unit == "TiB":
            return f"{count} B" if unit == "B" else f"{count:.2f} {unit}"
        count /= 1024


def transfer_stats(output):
    # --stats runs under LC_ALL=C with --no-human-readable. Missing counters stay absent.
    counters = {"Literal data": "增量数据", "Matched data": "复用数据",
                "Total bytes sent": "实际发送", "Total bytes received": "实际接收"}
    for line in output.splitlines():
        key, _, value = line.partition(":")
        number = value.strip().removesuffix(" bytes")
        if key in counters and number.isdecimal():
            print(f"{counters[key]}    {size_text(int(number))}", flush=True)


def sync_images(ssh: list[str], root: str, images: dict[str, Path]):
    """Only publish complete verified tars. Retry with the same command after interruption."""
    if not images:
        return
    checks = {}
    for stem, path in images.items():
        if (not ID.fullmatch(stem) or path.name != f"{stem}.tar"
                or path.is_symlink() or not path.is_file()):
            raise DevtoolError(f"invalid image input for {stem}")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        checks[path.name] = f"{digest}  {path.name}\n"

    env = external_environment()
    env["LC_ALL"] = "C"
    quoted = shlex.quote(root)

    def remote(command, manifest, stage):
        result = subprocess.run([*ssh, command], input=manifest, text=True, capture_output=True,
                                errors="replace", env=env)
        if result.returncode:
            raise DevtoolError(f"remote image {stage} failed ({result.returncode})")
        return result.stdout.splitlines()

    changed = remote(f"mkdir -p {quoted} && cd {quoted} || exit 1\n{_PREPARE}",
                     "".join(checks.values()), "preparation")
    if len(set(changed)) != len(changed) or not set(changed).issubset(checks):
        raise DevtoolError("unexpected image preparation output")
    print(f"镜像总数    {len(checks)} 个，待同步 {len(changed)} 个，未变化 {len(checks) - len(changed)} 个", flush=True)
    if not changed:
        return

    # rsync supplies its own '-l user host', replacing the final '-- user@host'.
    sources = [str(path.absolute()) for path in images.values() if path.name in changed]
    cmd = ["rsync", "--checksum", "--no-whole-file", "--compress", "--times", "--partial", "--copy-dest=..",
           "--protect-args", "--stats", "--no-human-readable", "-e", shlex.join(ssh[:-2]),
           "--", *sources, f"{ssh[-1]}:{root}/image/.partial/"]
    result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            errors="replace", env=env)
    if result.returncode:
        raise DevtoolError(f"image rsync failed ({result.returncode}), rerun to resume")
    transfer_stats(result.stdout)

    remote(f"set -e\ncd {quoted}/image/.partial\nsha256sum --check --status -\n"
           f"mv -f {shlex.join(changed)} ../", "".join(checks[name] for name in changed), "verification")
