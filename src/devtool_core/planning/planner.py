"""Resolve configured operations and render argument vectors in dependency order."""
from __future__ import annotations

from pathlib import Path
from dataclasses import replace
from .graph import TaskGraph
from .parameters import ParameterResolver
from ..model import DevtoolError, Project, Plan, Step, CommandStep, identifier


def action_task(project: Project, action: str, module: str | None = None) -> str:
    identifier(action, "action")
    if module is not None:
        identifier(module, "module")
    if (module or project.default_module) in project.disabled_tasks:
        raise DevtoolError(f"task {module or project.default_module!r} is disabled")
    candidates = ([f"{action}.{module}"] if module is not None
                  else [f"{action}.{project.default_module}", action])
    for name in candidates:
        if name in project.tasks or name in project.aliases:
            return project.aliases.get(name, name)
    raise DevtoolError(f"no task for {action} {module or project.default_module}; use devtool list")


def make_plan(project: Project, requested: str, overrides: dict[str,str] | None=None, *, forwarded: tuple[str,...]=()) -> Plan:
    requested=project.aliases.get(requested,requested)
    graph=TaskGraph(project.tasks)
    if requested not in project.tasks:
        if requested in project.disabled_tasks:
            raise DevtoolError(f"task {requested!r} is disabled")
        raise DevtoolError(f"unknown task {requested!r}")
    parameters = ParameterResolver(project, overrides)
    render, condition = parameters.render, parameters.condition
    from ..runtime.naming import project_naming_environment
    naming_env = project_naming_environment(project)

    if not condition(project.tasks[requested].when):
        raise DevtoolError(f"requested task {requested!r} is disabled by its condition")
    ordered=graph.order((requested,),enabled=lambda task: condition(task.when))
    prepared_targets = {transfer["target"] for task in ordered for transfer in task.transfers
                        if transfer["kind"] == "remote-prepare"}
    resolved_targets = {}

    def resolved_target(name):
        if name not in resolved_targets:
            from ..runtime.targets import resolve_target
            if project.targets[name].kind == "managed":
                raise DevtoolError("managed tasks require --device-config and a verified deployment")
            target = resolve_target(project.targets[name], render, project.root, project.remote_workspace_prefix)
            if name in prepared_targets:
                if target.engine not in ("", "./devtool"):
                    raise DevtoolError("remote preparation installs ./devtool, not a custom remote engine")
                target = replace(target, engine="./devtool")
            resolved_targets[name] = target
        return resolved_targets[name]

    def preparation_env(target):
        from ..runtime.naming import project_origin, scoped_prefixes, workspace_origin
        owner = workspace_origin(project.root, target, project_origin(project.root))
        values = {**naming_env, "DEVTOOL_LOCAL_USER": owner.local_user, "DEVTOOL_LOCAL_USER_KEY": owner.local_user_key,
                  "DEVTOOL_WORKSPACE_ID": owner.workspace_id, "DEVTOOL_REMOTE_HOST": target.host,
                  "DEVTOOL_REMOTE_PORT": str(target.port), "DEVTOOL_REMOTE_WORKDIR": target.workdir,
                  "DEVTOOL_REMOTE_ENGINE": str(Path(target.workdir) / "devtool")}
        values.update({"DEVTOOL_USER_PREFIX_" + name.upper(): value for name, value in scoped_prefixes(project.prefixes, owner).items()})
        return values

    steps=[];resources=set();artifacts={};required_paths={};verify_manifests={};manifest_outputs={};images={};required_tools={};recovery_steps={};cleanup_steps={}
    deploy_aliases = {target for alias, target in project.aliases.items()
                      if alias.split(".", 1)[0] in ("deploy", "update")} if project.transfer_history.enabled else set()

    def local_output(text):
        relative=Path(render(text));dest=(project.root/relative).resolve()
        if relative.is_absolute() or ".." in relative.parts or not dest.is_relative_to(project.root) or dest==project.root:
            raise DevtoolError(f"path escapes project or points to its root: {text}")
        return project.root/relative

    def command_step(task,spec,index,extra=()):
        folder=render(spec.cwd if spec.cwd is not None else task.cwd)
        target_name=spec.target or task.target
        env={key:render(item) for key,item in {**task.env,**spec.env}.items()}
        secrets={**task.secret_env,**spec.secret_env}
        if set(env)&set(secrets): raise DevtoolError(f"secret/non-secret environment conflict in {task.name}")
        timeout=spec.timeout or task.timeout
        policy = spec.interrupt_policy or task.interrupt_policy
        grace = spec.termination_grace_seconds or task.termination_grace_seconds
        optional = tuple(render(item) for argv, when in spec.arguments if condition(when) for item in argv)
        argv=tuple(render(item) for item in spec.argv)+optional+tuple(extra)
        if not argv[0]: raise DevtoolError(f"empty executable in {task.name}")
        transfer_info = {}
        if project.transfer_history.enabled:
            from ..runtime.rsync import prepare_rsync
            argv, transfer_info = prepare_rsync(argv)
            if transfer_info:
                env["LC_ALL"] = "C"
                if spec.transfer_module:
                    transfer_info["module"] = spec.transfer_module
            elif target_name == "local" and (task.name.split(".", 1)[0] in ("deploy", "update")
                                           or task.name in deploy_aliases):
                transfer_info = {"kind": "deployment"}
        if target_name!="local":
            if secrets: raise DevtoolError(f"remote step in {task.name} requires target-side credentials")
            from ..runtime.targets import target_command
            target=resolved_target(target_name)
            if target_name in prepared_targets:
                env.update(preparation_env(target))
            return Step(task.name,index,target_command(target,argv,folder,env),project.root,{}, {},timeout,target.name,target.kind,task.tools,transfer_info,policy,grace)
        if project.config is not None:
            env["DEVTOOL_CONFIG"] = str(project.config)
            env["DEVTOOL_PROJECT_ROOT"] = str(project.root)
            env.update(naming_env)
            preparation = next((transfer for transfer in task.transfers if transfer["kind"] == "remote-prepare"), None)
            if preparation is not None:
                env.update(preparation_env(resolved_target(preparation["target"])))
        relative=Path(folder);cwd=(project.root/relative).resolve()
        if relative.is_absolute() or not cwd.is_relative_to(project.root):
            raise DevtoolError(f"task {task.name} cwd escapes the project")
        return Step(task.name,index,argv,cwd,env,secrets,timeout,tools=task.tools,transfer_info=transfer_info,interrupt_policy=policy,termination_grace_seconds=grace)

    for task in ordered:
        resources.update(task.resources);index=0
        for transfer in task.transfers:
            from ..delivery.planning import transfer_command
            index+=1
            remote_target=resolved_target(transfer["target"]) if "target" in transfer else None
            args=transfer_command(transfer,remote_target,render,project.root,project.config)
            tools={"rsync":("ssh","rsync"),"registry":("ssh","docker"),"oci-delta":("ssh","rsync","docker"),"remote-prepare":("ssh",)}.get(transfer["kind"],())
            env={};transfer_info={}
            if project.transfer_history.enabled and remote_target:
                kind=transfer["kind"]
                transfer_info={"kind":kind,"direction":"send" if kind!="registry" else "push-pull"}
                if "source" in transfer:
                    transfer_info["sources"] = [render(transfer["source"])]
                for key in ("destination", "image", "remote_image"):
                    if key in transfer:
                        transfer_info[key] = render(transfer[key])
                if kind == "oci-delta":
                    transfer_info.update(host=remote_target.host, port=remote_target.port)
                if kind in ("rsync","oci-delta"):
                    env["LC_ALL"]="C"
            steps.append(Step(task.name,index,args,project.root,env, {},task.timeout,remote_target.name if remote_target else "local","transfer",tuple(dict.fromkeys((*tools,*task.tools))),transfer_info,task.interrupt_policy,task.termination_grace_seconds))
        active=[spec for spec in (task.steps or tuple(CommandStep(argv) for argv in task.commands)) if condition(spec.when)]
        extra=forwarded if task.name==requested else ()
        if extra and (len(active)!=1 or any(not isinstance(item,str) or "\0" in item for item in extra)):
            raise DevtoolError("arguments after -- require a requested task with exactly one command")
        for spec in active:
            index+=1;steps.append(command_step(task,spec,index,extra))
        if task.on_failure: recovery_steps[task.name]=tuple(command_step(task,CommandStep(argv),i) for i,argv in enumerate(task.on_failure,1))
        if task.cleanup: cleanup_steps[task.name]=tuple(command_step(task,CommandStep(argv),i) for i,argv in enumerate(task.cleanup,1))
        if task.tools: required_tools[task.name]=task.tools
        if task.artifacts: artifacts[task.name]=tuple(local_output(item) for item in task.artifacts)
        if task.requires: required_paths[task.name]=tuple(local_output(item) for item in task.requires)
        if task.verify_manifests: verify_manifests[task.name]=tuple(local_output(item) for item in task.verify_manifests)
        if task.manifest: manifest_outputs[task.name]=local_output(task.manifest)
        if task.images:
            from ..runtime.docker import image_ref
            images[task.name]=tuple(image_ref(render(item)) for item in task.images)
    components = None
    if project.components:
        from .components import resolve
        components = resolve(project, parameters, steps)
    parameters.check_unused()
    return Plan(project.name,project.root,requested,tuple(task.name for task in ordered),tuple(steps),parameters.used,
                tuple(sorted(resources)),artifacts,required_paths=required_paths,verify_manifests=verify_manifests,
                manifest_outputs=manifest_outputs,images=images,required_tools=required_tools,
                recovery_steps=recovery_steps,cleanup_steps=cleanup_steps,transfer_history=project.transfer_history,config=project.config,effective_config=project.effective_config,
                components=components, ssh_targets=tuple(sorted({(x.host,x.port) for x in resolved_targets.values() if x.kind=="ssh"})))
