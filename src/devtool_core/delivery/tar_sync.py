"""Transfer selected tar files over the SSH session used for deployment."""
import hashlib
from pathlib import Path
import re
import shlex
import subprocess
from time import monotonic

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


def _counter(line):
    # --stats runs under LC_ALL=C with --no-human-readable. Missing counters stay absent.
    counters = {"Literal data": "增量数据", "Matched data": "复用数据",
                "Total bytes sent": "实际发送", "Total bytes received": "实际接收"}
    key, _, value = line.partition(":")
    number = value.strip().removesuffix(" bytes")
    if key in counters and number.isdecimal():
        return f"{counters[key]}    {size_text(int(number))}"


def _transfer(cmd, env):
    # progress2 reports logical bytes processed, including matched blocks.
    # Decode both CR and LF records. Never forward raw rsync or SSH diagnostics.
    stats = []
    previous = -1
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, errors="replace", env=env) as proc:
        try:
            for line in proc.stdout:
                # rsync 3.5.2 appends B even with --no-human-readable.
                match = re.match(r"\s*([0-9]+)B? +([0-9]{1,3})% ", line)
                if match:
                    amount, percent = map(int, match.groups())
                    if previous < percent <= 100:
                        print(f"归档处理    {percent:3d}%  {size_text(amount)}", flush=True)
                        previous = percent
                elif counter := _counter(line):
                    stats.append(counter)
            code = proc.wait()
        except BaseException:
            proc.kill()
            raise
    if code:
        raise DevtoolError(f"image rsync failed ({code}), rerun to resume")
    for counter in stats:
        print(counter, flush=True)


def sync_images(ssh: list[str], root: str, images: dict[str, Path]):
    """Only publish complete verified tars. Retry with the same command after interruption."""
    if not images:
        return
    checks = {}
    for stem, path in images.items():
        if (not ID.fullmatch(stem) or path.name != f"{stem}.tar"
                or path.is_symlink() or not path.is_file()):
            raise DevtoolError(f"invalid image input for {stem}")
        print(f"[本地校验] {path.name}  {size_text(path.stat().st_size)}", flush=True)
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

    print("正在比对远端镜像归档…", flush=True)
    changed = remote(f"mkdir -p {quoted} && cd {quoted} || exit 1\n{_PREPARE}",
                     "".join(checks.values()), "preparation")
    if len(set(changed)) != len(changed) or not set(changed).issubset(checks):
        raise DevtoolError("unexpected image preparation output")
    print(f"镜像总数    {len(checks)} 个，待同步 {len(changed)} 个，未变化 {len(checks) - len(changed)} 个", flush=True)
    for name in checks:
        state = "待传输" if name in changed else "复用归档"
        print(f"[{state}] {name}", flush=True)
    if not changed:
        return

    # rsync supplies its own '-l user host', replacing the final '-- user@host'.
    sources = [str(path.absolute()) for path in images.values() if path.name in changed]
    started = monotonic()
    print("正在增量传输镜像归档…", flush=True)
    cmd = ["rsync", "--info=progress2", "--outbuf=N", "--checksum", "--no-whole-file", "--compress", "--times", "--partial", "--copy-dest=..",
           "--protect-args", "--stats", "--no-human-readable", "-e", shlex.join(ssh[:-2]),
           "--", *sources, f"{ssh[-1]}:{root}/image/.partial/"]
    _transfer(cmd, env)

    print("正在校验远端镜像归档…", flush=True)
    remote(f"set -e\ncd {quoted}/image/.partial\nsha256sum --check --status -\n"
           f"mv -f {shlex.join(changed)} ../", "".join(checks[name] for name in changed), "verification")
    print(f"归档传输及校验完成，耗时 {monotonic() - started:.1f} 秒。", flush=True)
