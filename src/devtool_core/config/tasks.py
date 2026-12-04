"""Validate command shorthand, task steps, transfer fields and task policy."""
from __future__ import annotations

from ..model import DevtoolError, NAME, SENSITIVE, Task, CommandStep, ExcludedValues, identifier, strings, text, naming_environment_key
from .schema import fields, mapping, parse_command, parse_commands
from .preparation import parse_preparation


def conditions(value, label, parameters):
    result={}
    for key,expect in mapping(value,label).items():
        if key not in parameters: raise DevtoolError(f"unknown condition parameter {key}")
        negative = isinstance(expect, dict)
        if negative:
            fields(expect, {"not"}, label)
            if "not" not in expect: raise DevtoolError(f"missing not condition in {label}")
            expect = expect["not"]
        choices=expect if isinstance(expect,list) else [expect]
        if not choices: raise DevtoolError(f"empty condition in {label}")
        parsed=tuple(parameters[key].parse(item,key) for item in choices)
        result[key]=ExcludedValues(parsed) if negative else parsed
    return result


def environment(value,label,secret=False):
    result=mapping(value,label)
    for key,item in result.items():
        if key in {"DEVTOOL_CONFIG", "DEVTOOL_PROJECT_ROOT"} or naming_environment_key(key) or not NAME.fullmatch(key) or not isinstance(item,str) or "\0" in item or (not secret and SENSITIVE.search(key)) or (secret and not NAME.fullmatch(item)):
            raise DevtoolError(f"invalid environment entry in {label}")
    return dict(result)


def parse_transfers(value, key, targets):
    raw_transfers = value
    if not isinstance(raw_transfers, list):
        raise DevtoolError(f"{key}.transfers must be an array of tables")
    transfers = []
    for transfer in raw_transfers:
        if not isinstance(transfer, dict):
            raise DevtoolError(f"invalid transfer in {key}")
        kind = transfer.get("kind")
        if not isinstance(kind, str):
            raise DevtoolError(f"transfer kind must be a string in {key}")
        required = {"rsync": {"source", "destination", "target"},
                    "registry": {"image", "target"},
                    "oci-delta": {"image", "target", "destination"},
                    "archive-pack": {"source", "destination"},
                    "archive-unpack": {"source", "destination"}}.get(kind)
        if required is None:
            raise DevtoolError(f"unknown transfer kind in {key}: {kind!r}")
        optional = {"remote_image"} if kind == "registry" else set()
        fields(transfer, {"kind", *required, *optional}, f"{key}.transfer")
        if not required.issubset(transfer):
            raise DevtoolError(f"missing transfer fields in {key}: {', '.join(sorted(required - set(transfer)))}")
        for field, value in transfer.items():
            text(value, f"{key}.transfer.{field}")
        if "target" in required and (transfer["target"] not in targets or targets[transfer["target"]].kind != "ssh"):
            raise DevtoolError(f"transfer in {key} requires a named SSH target")
        transfers.append(dict(transfer))
    return transfers


def interrupt_settings(spec, label, *, inherit=False):
    policy = spec.get("interrupt_policy", None if inherit else "terminate")
    grace = spec.get("termination_grace_seconds", None if inherit else 3)
    if ("interrupt_policy" in spec or policy is not None) and policy not in ("terminate", "drain"):
        raise DevtoolError(f"{label}.interrupt_policy must be 'terminate' or 'drain'")
    if ("termination_grace_seconds" in spec or grace is not None) and (type(grace) is not int or grace < 1):
        raise DevtoolError(f"{label}.termination_grace_seconds must be a positive integer")
    return policy, grace


TASK_FIELDS = {"description", "dependencies", "commands", "cwd", "env", "secret_env", "resources", "timeout", "artifacts", "target", "prepare", "transfers", "requires", "verify_manifests", "manifest", "images", "tools", "steps", "when", "on_failure", "cleanup", "forward_args", "interrupt_policy", "termination_grace_seconds"}


def parse_tasks(data, defaults, parameters, targets):
    global_env=environment(defaults.get("env",{}),"defaults.env")
    tasks: dict[str, Task] = {}
    for key, value in mapping(data.get("commands", {}), "commands").items():
        identifier(key, "command name")
        tasks[key] = Task(key, commands=parse_commands(value, f"commands.{key}", shortcut=True),env=dict(global_env))
    for key, value in mapping(data.get("tasks", {}), "tasks").items():
        if key in tasks:
            raise DevtoolError(f"duplicate task {key!r} in commands and tasks")
        identifier(key, "task name")
        spec = fields(value, TASK_FIELDS, f"task {key}")
        description = spec.get("description", "")
        if not isinstance(description, str):
            raise DevtoolError(f"description for {key} must be a string")
        deps = strings(spec.get("dependencies", []), f"{key}.dependencies")
        if len(set(deps)) != len(deps):
            raise DevtoolError(f"duplicate dependencies in {key}")
        commands = parse_commands(spec.get("commands", []), f"{key}.commands")
        raw_steps=spec.get("steps",[])
        if not isinstance(raw_steps,list) or (commands and raw_steps):
            raise DevtoolError(f"task {key} must choose command list or step tables")
        forward_args = spec.get("forward_args", False)
        if type(forward_args) is not bool or (forward_args and len(commands or raw_steps) != 1):
            raise DevtoolError(f"task {key}.forward_args requires a boolean and exactly one configured command when enabled")
        command_steps=[]
        for i, raw in enumerate(raw_steps,1):
            label=f"{key}.steps[{i}]"
            item=fields(raw,{"command","cwd","env","secret_env","timeout","target","when","transfer_module","arguments","interrupt_policy","termination_grace_seconds"},label)
            step_target=item.get("target")
            if step_target is not None and (not isinstance(step_target,str) or step_target not in {"local",*targets}):
                raise DevtoolError(f"invalid target in {label}")
            timeout=item.get("timeout")
            if timeout is not None and (type(timeout) is not int or timeout<1):
                raise DevtoolError(f"invalid timeout in {label}")
            argument_groups = item.get("arguments", [])
            if not isinstance(argument_groups, list):
                raise DevtoolError(f"{label}.arguments must be an array")
            arguments = []
            for group in argument_groups:
                group = fields(group, {"argv", "when"}, label+".arguments")
                arguments.append((strings(group.get("argv"), label+".arguments.argv"),
                                  conditions(group.get("when", {}), label+".arguments.when", parameters)))
            command_steps.append(CommandStep(parse_command(item.get("command"),label),
                                             text(item["cwd"],label) if "cwd" in item else None,
                                             environment(item.get("env",{}),label),environment(item.get("secret_env",{}),label,True),
                                             timeout,step_target,conditions(item.get("when",{}),label,parameters),
                                             identifier(item["transfer_module"], label+".transfer_module") if "transfer_module" in item else "",
                                             tuple(arguments), *interrupt_settings(item, label, inherit=True)))
        recovery=parse_commands(spec.get("on_failure",[]),f"{key}.on_failure")
        cleanup=parse_commands(spec.get("cleanup",[]),f"{key}.cleanup")
        transfers = parse_transfers(spec.get("transfers", []), key, targets)
        if "prepare" in spec:
            transfers.insert(0, parse_preparation(spec["prepare"], key + ".prepare", targets, spec.get("target", "local")))
        if not commands and not command_steps and not deps and not transfers and not any(spec.get(field) for field in ("requires","verify_manifests","manifest","artifacts","images","tools")):
            raise DevtoolError(f"task {key} has no configured operation")
        cwd = text(spec.get("cwd", "."), f"{key}.cwd")
        env = {**global_env,**mapping(spec.get("env", {}), f"{key}.env")}
        for k, v in env.items():
            if naming_environment_key(k) or not NAME.fullmatch(k) or SENSITIVE.search(k) or not isinstance(v, str) or "\0" in v:
                raise DevtoolError(f"invalid environment entry in {key}")
        secret_env = mapping(spec.get("secret_env", {}), f"{key}.secret_env")
        for k, v in secret_env.items():
            if naming_environment_key(k) or not NAME.fullmatch(k) or not isinstance(v, str) or not NAME.fullmatch(v) or k in env:
                raise DevtoolError(f"invalid secret environment reference in {key}")
        resources = strings(spec.get("resources", ["project"]), f"{key}.resources")
        for resource in resources:
            identifier(resource, "resource")
        timeout = spec.get("timeout")
        if timeout is not None and (type(timeout) is not int or timeout < 1):
            raise DevtoolError(f"timeout for {key} must be a positive integer in seconds")
        artifacts = strings(spec.get("artifacts", []), f"{key}.artifacts")
        target = spec.get("target", "local")
        if target != "local" and (not isinstance(target, str) or target not in targets):
            raise DevtoolError(f"unknown target for {key}: {target!r}")
        if target != "local" and secret_env:
            raise DevtoolError(f"remote/container task {key} must use target-side secret configuration")
        requires = strings(spec.get("requires", []), f"{key}.requires")
        manifests = strings(spec.get("verify_manifests", []), f"{key}.verify_manifests")
        manifest = text(spec["manifest"], f"{key}.manifest") if "manifest" in spec else ""
        images = strings(spec.get("images", []), f"{key}.images")
        tools = strings(spec.get("tools", []), f"{key}.tools")
        if target != "local" and (artifacts or manifest or images):
            raise DevtoolError(f"task {key} declares local outputs but uses a non-local target")
        if manifest and not (artifacts or images):
            raise DevtoolError(f"task {key} manifest needs artifacts or images")
        policy, grace = interrupt_settings(spec, key)
        tasks[key] = Task(name=key, description=description, dependencies=deps, commands=commands, cwd=cwd,
                          env=dict(env), secret_env=dict(secret_env), resources=resources, timeout=timeout,
                          artifacts=artifacts, target=target, transfers=tuple(transfers), requires=requires,
                          verify_manifests=manifests, manifest=manifest, images=images, tools=tools, steps=tuple(command_steps), when=conditions(spec.get("when",{}),key,parameters),
                          on_failure=recovery, cleanup=cleanup, forward_args=forward_args, interrupt_policy=policy, termination_grace_seconds=grace)
    return (tasks, global_env)
