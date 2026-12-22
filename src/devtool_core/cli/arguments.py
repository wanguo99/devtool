"""Public command grammar."""
import argparse
from .. import __version__
from ..runtime.docker import DOCKER_ACTIONS, IMAGE_ACTIONS, native_options

ACTIONS = {
    "docker": {"export": "导出本地 Docker 镜像和摘要"},
    "config": {"set": "保存配置选择", "show": "显示当前选择", "clear": "清除配置选择"},
    "list": {},
    "source": {"download": "下载源码或镜像", "update": "更新 Git 仓库", "remove": "删除指定的本地 Git 检出"},
    "build": {},
    "clean": {},
    "distclean": {},
    "deploy": {
        "agent": "通过部署代理提交批准请求或查询状态",
        "install": "安装服务或配置", "update": "更新服务或指定配置", "clean": "清理服务或指定配置",
        **DOCKER_ACTIONS, **IMAGE_ACTIONS,
    },
}

DESCRIPTIONS = {
    "docker": "本机构建机的 Docker 操作",
    "config": "管理构建和部署配置",
    "list": "离线查看配置支持的任务",
    "source": "管理构建所需的源码和镜像",
    "build": "按依赖顺序构建任务",
    "clean": "执行任务的清理命令",
    "distclean": "执行深度清理，未指定任务时还会删除项目的 build、target 和 image 目录",
    "deploy": "在目标设备上管理服务和配置文件",
}


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)


class ProfileOption(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            raise argparse.ArgumentError(self, "同一配置只能指定一次")
        setattr(namespace, self.dest, True if self.nargs == 0 else values)


def add_profile(parser, kind, action=None):
    label = "构建" if kind == "build" else "部署"
    flags = ("-" + kind[0], f"--{kind}-profile")
    if action == "clear":
        parser.add_argument(*flags, action=ProfileOption, nargs=0, help=f"清除默认{label}配置")
    elif action == "set":
        parser.add_argument(*flags, action=ProfileOption, nargs="?", const=True, metavar="NAME",
                            help=f"保存默认{label}配置，省略名称时交互选择")
    else:
        parser.add_argument(*flags, action=ProfileOption, metavar="NAME", help=f"临时选择{label}配置，不改变默认值")


def parse(argv):
    parser = Parser(prog="devtool", epilog="用 devtool help build 查看命令用法，用 devtool list build 查看可用任务。")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--project", help="项目根目录")
    parser.set_defaults(usage_help=parser.print_help)
    groups = parser.add_subparsers(dest="group")
    help_cmd = groups.add_parser("help", help="查看命令用法")
    help_cmd.add_argument("command", nargs="?", choices=["help", *ACTIONS])
    help_cmd.add_argument("subcommand", nargs="?", help="例如 deploy 下的 update")
    topics = {(None, None): parser, ("help", None): help_cmd}
    for group, actions in ACTIONS.items():
        parent = groups.add_parser(group, help=DESCRIPTIONS[group], description=DESCRIPTIONS[group])
        topics[group, None] = parent
        parent.set_defaults(usage_help=parent.print_help)
        if group == "list":
            parent.set_defaults(usage_help=None)
            parent.add_argument("scope", nargs="?", choices=("source", "build", "deploy"),
                                help="省略时列出所有已选配置的任务")
            add_profile(parent, "build")
            add_profile(parent, "deploy")
            continue
        if not actions:
            parent.set_defaults(usage_help=None, action=group)
            parent.add_argument("task", nargs="?", help="任务名，省略时使用默认任务，见 devtool list build")
            add_profile(parent, "build")
            if group == "build":
                parent.add_argument("--jobs", type=int, help="临时指定并行作业数")
            continue
        if group == "deploy":
            parent.epilog = "install/update 传输并部署产物。clean 执行远端清理命令。其余命令通过 SSH 调用 Docker 操作容器或镜像。"
        commands = parent.add_subparsers(dest="action")
        for action, description in actions.items():
            cmd = commands.add_parser(action, help=description, description=description)
            topics[group, action] = cmd
            cmd.set_defaults(usage_help=None, task=None)
            if group == "docker":
                cmd.add_argument("--image", required=True)
                cmd.add_argument("--platform", required=True)
                cmd.add_argument("--repository", help="导出仓库名，使用镜像 ID 作为标签")
                cmd.add_argument("--output", required=True)
                continue
            if group == "config":
                if action in ("set", "clear"):
                    add_profile(cmd, "build", action)
                    add_profile(cmd, "deploy", action)
                continue
            if group == "deploy" and action == "agent":
                cmd.add_argument("--approval", help="提交时核对的审批 SHA256")
                cmd.add_argument("--evidence", help="验证报告 SHA256")
                cmd.add_argument("--file", help="上传的归档")
                cmd.add_argument("operation", choices=("verify", "uploads", "services", "service", "logs", "history", "approval", "submit", "receipt", "upload"))
                cmd.add_argument("key", nargs="?", help="服务或请求 ID")
            elif action == "rmi":
                cmd.add_argument("images", nargs="+", metavar="IMAGE", help="镜像 ID 或镜像引用，原样传递，不展开任务名")
            elif action == "images":
                cmd.add_argument("task", nargs="?", metavar="TASK|REPOSITORY[:TAG]", help="省略时查看设备上所有仓库")
            else:
                cmd.add_argument("task", nargs=None if action == "remove" else "?", help=f"任务名，见 devtool list {group}")
            if group == "source" or action in ("install", "update"):
                add_profile(cmd, "build")
            if group == "deploy":
                if action not in ("agent", "images", "rmi", "ps", "logs"):
                    cmd.add_argument("--request", help="代理请求 ID")
                    cmd.add_argument("--approval", help="核对代理审批 SHA256")
                add_profile(cmd, "deploy")
                cmd.set_defaults(native_args=[])
                native_options(cmd, action)
                cmd.add_argument("--dry-run", action="store_true", help="离线预览操作范围，不连接设备")
    args = parser.parse_args(argv)
    if args.group == "help":
        topic = topics.get((args.command, args.subcommand))
        if topic is None:
            help_cmd.error(f"unknown command: {args.command} {args.subcommand}")
        args.usage_help = topic.print_help
    if args.group == "list":
        if args.scope == "deploy" and args.build_profile is not None:
            parser.error("list deploy 只支持 --deploy-profile")
        if args.scope in ("source", "build") and args.deploy_profile is not None:
            parser.error(f"list {args.scope} 只支持 --build-profile")
    if getattr(args, "jobs", None) is not None and args.jobs < 1:
        parser.error("--jobs must be positive")
    return args
