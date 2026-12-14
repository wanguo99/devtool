"""Select only the declared sources for the requested operation."""
import json
import subprocess

from ..model import DevtoolError
from ..runtime import external_environment
from .git import repository


def matches(source):
    result = subprocess.run(["docker", "image", "inspect", source.url],
                            env=external_environment(), text=True, capture_output=True)
    if result.returncode:
        return False
    try:
        info = json.loads(result.stdout)[0]
        platform = "/".join([info["Os"], info["Architecture"]])
        if source.platform.count("/") == 2:
            platform += "/" + info.get("Variant", "")
        return platform == source.platform and any(
            ref.split("@")[-1] == source.url.split("@")[-1] for ref in info.get("RepoDigests") or [])
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return False


def run_source(args, config):
    tasks = [task for task in config.tasks.values() if task.source
             and (args.action == "download" or task.source.type == "git")
             and (task.name == args.task if args.task else task.source.default)]
    if args.task and not tasks:
        raise DevtoolError(f"no matching source for {args.action}: {args.task}")
    for task in tasks:
        source = task.source
        print(f"{args.action} {task.name}", flush=True)
        if source.type == "git":
            repository(config.root / task.source_dir, source, args.action)
        elif not matches(source):
            result = subprocess.run(["docker", "pull", "--platform", source.platform, source.url],
                                    env=external_environment())
            if result.returncode or not matches(source):
                raise DevtoolError(f"{task.name}: cannot verify image digest and platform")
    return 0
