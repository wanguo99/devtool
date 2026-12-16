"""Map selected tasks to Docker container names and pass native output through SSH."""
import argparse
import re
import shlex
import subprocess
import time

from ..model import DevtoolError
from . import external_environment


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
        value("--since")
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
    elif action == "rm":
        flag("-f", "--force", help="强制删除运行中的容器")
        flag("-l", "--link")
        flag("-v", "--volumes", help="同时删除匿名卷")
    elif action == "start":
        flag("-a", "--attach")
        flag("-i", "--interactive")
        value("--detach-keys")
    elif action in ("restart", "stop"):
        value("-t", "--timeout")
        value("-s", "--signal")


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
    def __init__(self, plan, action, options):
        if action not in DOCKER_ACTIONS:
            raise DevtoolError("unsupported Docker action")
        self.action = action
        self.options = options
        self.commands = self._commands(plan)

    def _commands(self, plan):
        action, options = self.action, self.options
        names = [row["container"]["container_name"] for row in plan.services.values()]
        if not names:
            raise DevtoolError("no containers selected")
        argv = ["docker", action, *options]
        if action == "logs":
            return [[*argv, name] for name in names]
        if action == "ps":
            # Docker combines repeated name filters with OR. Anchor the full name.
            names = [f"--filter=name=^/{re.escape(name)}$" for name in names]
        return [[*argv, *names]]

    def run(self, ssh):
        commands = self.commands
        action, options = self.action, self.options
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
