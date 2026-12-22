"""Run Docker container and image commands over SSH with native output."""
import argparse
import os
import re
import shlex
import subprocess
import time

from ..model import DevtoolError
from . import external_environment


IMAGE_ACTIONS = {"images": "列出设备镜像，可按任务或仓库筛选", "rmi": "按镜像 ID 或引用删除设备镜像"}
DOCKER_ACTIONS = {
    "start": "启动服务", "restart": "重启服务", "stop": "停止服务", "rm": "移除服务容器",
    "ps": "列出运行中的容器", "logs": "查看容器日志，默认输出全部保留的日志",
}


class Forward(argparse.Action):
    """Collect Docker subcommand options without interpreting their values."""
    def __call__(self, parser, namespace, values, option_string=None):
        option = [option_string] if self.nargs == 0 else [option_string, values]
        namespace.native_args = [*namespace.native_args, *option]


def native_options(cmd, action):
    def flag(*names, help=None):
        cmd.add_argument(*names, action=Forward, nargs=0, help=help)

    def value(*names, metavar="VALUE", help=None):
        cmd.add_argument(*names, action=Forward, metavar=metavar, help=help)

    if action == "logs":
        flag("-f", "--follow", help="持续跟踪新增日志，按 Ctrl+C 退出")
        value("-n", "--tail", metavar="N", help="每个容器显示最近 N 行，-n 0 -f 只看新增日志")
        flag("-t", "--timestamps")
        flag("--details")
        since = cmd.add_mutually_exclusive_group()
        since.add_argument("--since", action=Forward, metavar="VALUE", help="从指定时间或相对时长开始，例如 5m")
        since.add_argument("--since-start", action="store_true", help="从各容器最近一次启动开始查看日志")
        value("--until")
    elif action == "ps":
        flag("-a", "--all", help="包含已停止的容器")
        flag("-q", "--quiet")
        flag("-l", "--latest")
        flag("-s", "--size")
        flag("--no-trunc")
        value("-f", "--filter")
        value("-n", "--last")
        value("--format")
    elif action == "images":
        flag("-a", "--all", help="包含中间镜像")
        flag("-q", "--quiet", help="仅显示镜像 ID")
        flag("--digests")
        flag("--no-trunc")
        flag("--tree")
        value("-f", "--filter")
        value("--format")
    elif action == "rmi":
        flag("-f", "--force", help="强制删除指定镜像")
        flag("--no-prune", help="保留无标签的父镜像")
        value("--platform")
    elif action == "rm":
        flag("-f", "--force", help="强制删除运行中的容器")
        flag("-v", "--volumes", help="同时删除匿名卷")
    elif action == "start":
        flag("-a", "--attach", help="连接容器的标准输出和错误输出")
        flag("-i", "--interactive", help="连接标准输入，从终端交互时分配远端伪终端")
        value("--detach-keys", help="指定分离快捷键，例如 ctrl-x,ctrl-y")
    elif action in ("restart", "stop"):
        value("-t", "--timeout")
        value("-s", "--signal")


# Use the same container generation for inspection and logs, even across a recreate.
SINCE_START = '''name=$1
shift
state=$(docker inspect --type container --format '{{.Id}} {{.State.StartedAt}}' "$name") || exit $?
id=${state%% *}
started=${state#* }
case "$started" in
    0001-01-01T*) echo "$name: container has never started" >&2; exit 0 ;;
    ????-??-??T??:??:??*Z|????-??-??T??:??:??*[+-]??:??) ;;
    *) echo "$name: invalid container start time" >&2; exit 1 ;;
esac
exec docker logs --since "$started" "$@" "$id"
'''


# An idle docker logs can outlive a disconnected, non-PTY SSH session.
# Keep stdin open as a liveness signal without touching stdout or stderr.
FOLLOW = """exec 3<&0
"$@" </dev/null &
reader=$!
(read -r line <&3 || kill "$reader" 2>/dev/null) &
watch=$!
wait "$reader"
result=$?
kill "$watch" 2>/dev/null
exit "$result"
"""


class DockerExecutor:
    """Keep the offline preview and the remote argv identical."""
    def __init__(self, action, options, targets):
        if action not in DOCKER_ACTIONS and action not in IMAGE_ACTIONS:
            raise DevtoolError("unsupported Docker action")
        self.action = action
        self.options = options
        self.commands = self._commands(targets)

    @classmethod
    def containers(cls, plan, action, options, *, since_start=False):
        names = [row["container"]["container_name"] for row in plan.services.values()]
        executor = cls(action, options, names)
        if action == "logs" and since_start:
            executor.commands = [["sh", "-c", SINCE_START, "logs", name, *options] for name in names]
            return executor
        if action not in ("start", "stop", "restart") or (action == "restart" and not plan.all_services):
            return executor
        # Compose has no attach/interactive start or custom stop signal.
        if (action == "start" and options) or any(arg in ("-s", "--signal") for arg in options):
            return executor
        commands = []
        for module in plan.modules:
            services = [k for k, row in plan.services.items() if row["module"] == module]
            file = f"{plan.settings['root']}/compose-{module}.json"
            commands.append((["docker", "compose", "-f", file], services))
        executor.commands = []
        if action in ("stop", "restart"):
            executor.commands.extend([*prefix, "stop", *options, *keys] for prefix, keys in reversed(commands))
        if action in ("start", "restart"):
            executor.commands.extend([*prefix, "start", "--wait", "--wait-timeout", "120", *keys]
                                     for prefix, keys in commands)
        return executor

    def _commands(self, names):
        action = self.action
        argv = ["docker", action, *self.options]
        if any(not name or name.startswith("-") for name in names):
            raise DevtoolError("invalid Docker target")
        if action == "images":
            # A positional argument accepts one repository. Reference filters combine with OR.
            if len(names) > 1:
                names = [f"--filter=reference={name}" for name in names]
            return [[*argv, *names]]
        if not names:
            raise DevtoolError("no Docker targets selected")
        if action == "logs":
            return [[*argv, name] for name in names]
        if action == "ps":
            # Docker combines repeated name filters with OR. Anchor the full name.
            names = [f"--filter=name=^/{re.escape(name)}$" for name in names]
        return [[*argv, *names]]

    def run(self, ssh):
        commands = self.commands
        action, options = self.action, self.options
        # Docker handles detach keys in terminal mode. Keep piped input byte-transparent.
        if action == "start" and ("-i" in options or "--interactive" in options) and os.isatty(0):
            ssh = [ssh[0], "-t", *ssh[1:]]
        # Docker logs accepts exactly one container. Follow each stream concurrently.
        follow = action == "logs" and any(x in options for x in ("-f", "--follow"))
        parallel = follow and len(commands) > 1
        active = []
        try:
            for command in commands:
                remote = ["sh", "-c", FOLLOW, "follow", *command] if follow else command
                stdin = None if action == "start" else subprocess.DEVNULL
                process = subprocess.Popen([*ssh, shlex.join(remote)], env=external_environment(),
                                           stdin=subprocess.PIPE if follow else stdin)
                active.append(process)
                if not parallel:
                    code = process.wait()
                    active.remove(process)
                    if follow:
                        process.stdin.close()
                    if code:
                        return code
            while active:
                for process in active.copy():
                    code = process.poll()
                    if code is not None:
                        active.remove(process)
                        process.stdin.close()
                        if code:
                            return code
                if active:
                    time.sleep(0.1)
        finally:
            for process in active:
                if follow:
                    process.stdin.close()
                else:
                    process.terminate()
            for process in active:
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        return 0
