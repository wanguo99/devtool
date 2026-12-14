"""Verify a portable release before constructing its target transaction."""
from __future__ import annotations

from contextlib import ExitStack
import re

from .device import DELIVERY, LEDGER
from ..delivery import managed
from ..delivery.managed_target import validate, validate_private, Rejected
from ..model import DevtoolError
from ..planning.device import bind
from ..runtime.output import output_root
from ..runtime.ssh_session import command_options, device_known_hosts, password_session

DIGEST = re.compile("[a-f0-9]{64}")


def add_options(parser):
    for flag in ("build-id", "image", "expected-root", "existing", "existing-root",
                 "request-id", "expected-revision", "plan-sha256", "service", "instance-root", "instance-project"):
        parser.add_argument("--" + flag)
    for flag in ("allow-test-only", "apply"):
        parser.add_argument("--" + flag, action="store_true")
    parser.add_argument("--cache-from", metavar="REMOTE_ROOT",
                        help="reuse matching OCI entries from a retired instance on the deploy target")
    parser.add_argument("--tail", type=int)
    parser.add_argument("--grant", action="append", default=[])
    parser.add_argument("--ssh-auth", choices=("key", "password"))
    parser.add_argument("--passwd-file")


def verify(args, root, project, verification):
    from ..artifacts import firmware

    if args.image or args.expected_root:
        if not (args.image and DIGEST.fullmatch(args.expected_root or "")) or args.build_id:
            raise DevtoolError("explicit packages require --image and --expected-root, without --build-id")
        image = root / args.image
    else:
        if project is None:
            raise DevtoolError("select a configured project or an explicit approved package")
        from ..execution.components import select

        candidate = select(project, build_id=args.build_id, verification=verification)
        args.expected_root = candidate["manifest_sha256"]
        image = output_root(root) / "image" / candidate["release_id"]
        if candidate.get("scope") == "partial" and not (args.existing or args.existing_root):
            args.existing = candidate["parent"]["path"]
            args.existing_root = candidate["parent"]["manifest_sha256"]
    purpose = {"deploy": "install", "update": "update"}.get(args.operation, "inspect")
    existing = root / args.existing if args.existing else None
    doc = firmware.verify(image, expected_root=args.expected_root, purpose=purpose,
                          existing=existing, existing_root=args.existing_root, verification=verification)
    if doc["scope"] == "partial" and (args.operation != "update" or set(doc["images"]) != {args.action}):
        raise DevtoolError("partial firmware requires update " + " ".join(sorted(doc["images"])))
    return doc, image


def specification(doc, image, args, device, profiles):
    declaration = doc["deploy"]
    graph, private = bind(declaration, device, profiles)
    profile = profiles[declaration["profile"]]
    if device.get("architecture", doc["architecture"]) != doc["architecture"]:
        raise DevtoolError("device architecture differs")
    services, checks, oneshot = {}, {}, []
    images = {**doc["compatibility"].get("retained_images", {}), **doc["images"]}
    for name, task in graph["tasks"].items():
        row = dict(task["container"])
        if set(row) & {"entrypoint", "command", "image", "depends_on"}:
            raise DevtoolError("service process, image and ordering must come from the task")
        argv, = task["commands"]
        row.update(image=images[doc["services"][name]]["config_digest"],
                   entrypoint=argv[:1], command=argv[1:])
        if task.get("oneshot"):
            oneshot.append(name)
        if "check" in task:
            checks[name] = task["check"]
            row.setdefault("healthcheck", {"test": ["CMD", *task["check"]], "interval": "5s",
                                           "timeout": "4s", "retries": 20})
        for dep in task.get("dependencies", []):
            before = graph["tasks"][dep]
            if before.get("oneshot"):
                condition = "service_completed_successfully"
            elif before.get("check") or before["container"].get("healthcheck"):
                condition = "service_healthy"
            else:
                raise DevtoolError("managed dependency lacks a readiness check")
            row.setdefault("depends_on", {})[dep] = {"condition": condition}
        services[name] = row
    storage = device.get("docker_storage", {})
    spec = dict(compose=dict(services=services, networks=graph["networks"], volumes=graph["volumes"]),
                checks=checks, oneshot=oneshot, manifest_sha256=args.expected_root,
                required=declaration.get("required", {}), known_networks=profile.get("known_networks", []),
                allow_host_network=profile.get("allow_host_network", False),
                docker_root=storage.get("docker_root"), docker_storage=storage)
    try:
        validate(spec)
        validate_private(spec, private)
    except Rejected as exc:
        raise DevtoolError(str(exc)) from None
    if args.action and (args.operation != "update" or args.action not in doc["images"]):
        raise DevtoolError("unknown update image")
    paths = {row["config_digest"]: image / "oci" / key / "payload"
             for key, row in doc["images"].items() if not args.action or key == args.action}
    return spec, paths, private


def operate(args, root, declaration, device, profiles, *, project=None):
    operation = args.operation
    call = {}
    if operation in DELIVERY or operation == "device-check":
        from ..artifacts.firmware import Verification

        verification = Verification()
        doc, image = verify(args, root, project, verification)
        if declaration is not None and declaration != doc["deploy"]:
            raise DevtoolError("project deployment declaration differs from approved release")
        declaration = doc["deploy"]
        spec, images, private = specification(doc, image, args, device, profiles)
        if operation == "device-check" or args.dry_run:
            return {"mode": "offline-plan", "target_checked": False, "release_id": doc["release_id"], "image_checked": True,
                    "manifest_sha256": args.expected_root, "test_only": doc["test_only"],
                    "scope": doc["scope"], "images": [args.action] if args.action else sorted(doc["images"]),
                    "activation_allowed": False, "services": sorted(doc["services"])}
        if doc["fixture"] or (doc["test_only"] and not args.allow_test_only):
            raise DevtoolError("release not approved for activation")
        if set(spec["required"].get(operation, ())) - set(args.grant):
            raise DevtoolError("missing explicit operation authorization")
        if not args.image:
            from ..execution.components import protect

            result = protect(output_root(root), doc["release_id"], "delivery-" + args.expected_root,
                             verification=verification)
            if result["manifest_sha256"] != args.expected_root:
                raise DevtoolError("could not protect the approved release")
        call = dict(spec=spec, images=images, verification=verification, files=private,
                    partial=bool(args.action) or doc["scope"] == "partial")
        if args.cache_from is not None:
            call["cache_from"] = args.cache_from
    elif operation not in LEDGER or args.action or any((args.build_id, args.image, args.expected_root,
            (args.request_id and operation != "cancel-transfer"), args.allow_test_only, args.existing, args.existing_root, args.dry_run)):
        raise DevtoolError("unsupported operation or delivery options on a ledger action")
    if declaration:
        if args.instance_root or args.instance_project:
            raise DevtoolError("conflicting instance selectors")
        directory, project = declaration["root"], declaration["project"]
    else:
        directory, project = args.instance_root, args.instance_project
        if not directory or not project:
            raise DevtoolError("choose a project or specify both instance selectors")
    host, port = device["host"], device.get("port", 22)
    password = device.get("password")
    use_password = password is not None
    if args.passwd_file or args.ssh_auth:
        auth = (["--passwd-file", args.passwd_file] if args.passwd_file else []) + (
            ["--ssh-auth", args.ssh_auth] if args.ssh_auth else [])
        _, auth_host, _, password = command_options(auth)
        use_password = auth_host is not None
    with ExitStack() as stack:
        known_hosts = stack.enter_context(device_known_hosts(host, port, device.get("host_key")))
        if use_password:
            stack.enter_context(password_session(host, password, port=port, known_hosts=known_hosts))
        common = dict(host=host, root=directory, project=project, port=port, known_hosts=known_hosts)
        revision = args.expected_revision
        if operation in {"stop", "start", "rollback"} and revision is None:
            revision = managed.run("status", **common)["revision"]
        result = managed.run(operation, expected_revision=revision, request_id=args.request_id,
                           apply=args.apply, plan_sha256=args.plan_sha256, grants=args.grant,
                           service=args.service, tail=args.tail if args.tail is not None else 100, **common, **call)
        if operation in DELIVERY:
            result.update(target=host, images=[args.action] if args.action else sorted(doc["images"]))
        return result
