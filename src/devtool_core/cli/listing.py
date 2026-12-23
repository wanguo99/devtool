"""Describe selected tasks using configuration only."""
from ..config.loader import load
from ..config.selection import selection
from ..planning.graph import ordered
from .arguments import ACTIONS


def table(header, rows):
    if not rows:
        return "（无任务）"

    def width(value):
        return sum(1 if char.isascii() else 2 for char in value)

    data = [header, *rows]
    widths = [max(map(width, column)) for column in zip(*data)]
    return "\n".join("  ".join(value + " " * (size - width(value))
                               for value, size in zip(row, widths)).rstrip() for row in data)


def flag(value):
    return "是" if value else "否"


def source_tasks(tasks):
    rows = [(task.name, task.source.type, flag(task.source.default))
            for task in tasks.values() if task.source]
    return table(("任务名称", "类型", "默认下载"), rows)


def build_tasks(tasks):
    default = ordered(tasks, ["all"]) if "all" in tasks else []
    names = {task.name for task in default}
    extra = [task for task in tasks.values() if task.build and task.name not in names]
    rows = [(task.name, flag(task.name in names), flag(task.clean), flag(task.distclean))
            for task in default + extra]
    result = table(("任务名称", "默认构建", "clean", "distclean"), rows)
    groups = [task.name for task in tasks.values() if task.dependencies and not task.build and task.name != "all"]
    if groups:
        result += "\n任务组    " + " ".join(groups)
    return result


def deploy_tasks(data):
    from ..config.device import decode
    from ..planning.device import module_order
    from ..runtime.docker import DOCKER_ACTIONS

    _, settings, modules, _, _ = decode(data)
    rows = []
    if settings.get("agent"):
        rows.append(("agent", "代理", "services service logs history approval uploads submit receipt verify" +
                     (" upload" if settings.get("agent_inbox") else "")))
        if settings.get("agent_only"):
            return table(("任务名称", "类型", "支持操作"), rows)
    for alias, profile in settings.get("shared", {}).items():
        rows.append((alias, "共享服务", f"install update ps logs images ({profile})"))
    for name in module_order(modules):
        module = modules[name]
        actions = [action for action in ACTIONS["deploy"] if action in DOCKER_ACTIONS or action == "images" or action in module["commands"]]
        if "load" not in settings["commands"]:
            actions = [a for a in actions if a not in ("install", "update")]
        rows.append((name, "服务", " ".join(actions) or "—"))
    rows.extend((name, "配置", "install update clean") for name, row in modules.items() if "files" in row)
    return table(("任务名称", "类型", "支持操作"), rows)


def list_tasks(root, entries, args):
    labels, sections = [], []
    kinds = {"build": "构建配置", "deploy": "部署配置"}
    selected = "build" if args.scope == "source" else args.scope
    for kind in ([selected] if selected else kinds):
        label = kinds[kind]
        path = selection(root, entries, kind, getattr(args, kind + "_profile"), optional=not args.scope)
        labels.append(f"{label}    {path.stem if path else '未选择'}")
        if not path:
            continue
        config = load(root, path)
        if kind == "deploy":
            sections.append("======== deploy ========\n" + deploy_tasks(config.data))
            continue
        if args.scope != "build":
            sections.append("======== source ========\n" + source_tasks(config.tasks))
        if args.scope != "source":
            sections.append("======== build ========\n" + build_tasks(config.tasks))
    if not sections:
        sections.append("请先运行 devtool config set，或用 devtool list build --build-profile NAME 临时查询。")
    divider = "=" * 64
    summary = "\n".join([divider, *labels, divider])
    print("\n\n".join([summary, *sections]))
    return 0
