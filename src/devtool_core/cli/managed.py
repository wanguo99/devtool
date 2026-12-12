"""Verify a portable release before constructing its target transaction."""
from __future__ import annotations

from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from ..delivery import managed
from ..delivery.managed_target import validate, Rejected
from ..model import DevtoolError
from ..planning.device import bind
from ..runtime import external_environment
from ..runtime.ssh_session import command_options, password_session

DIGEST = re.compile("[a-f0-9]{64}")
DELIVERY = {"deploy", "update"}
LEDGER = {"start", "stop", "status", "rollback", "logs", "clean", "clean-cache", "clean-images",
          "restore-retired", "recover", "cancel-transfer"}


def add_options(parser):
    for flag in ("build-id", "image", "expected-root", "verifier", "verifier-sha256", "existing", "existing-root",
                 "request-id", "expected-revision", "plan-sha256", "service", "instance-root", "instance-project"):
        parser.add_argument("--" + flag)
    for flag in ("plan-only", "allow-test-only", "apply"):
        parser.add_argument("--" + flag, action="store_true")
    parser.add_argument("--cache-from", metavar="REMOTE_ROOT",
                        help="reuse matching OCI entries from a retired instance on the deploy target")
    parser.add_argument("--tail", type=int)
    parser.add_argument("--grant", action="append", default=[])
    parser.add_argument("--ssh-auth", choices=("key", "password"))
    parser.add_argument("--passwd-file")


def verify(args, root):
    if not (args.verifier and DIGEST.fullmatch(args.verifier_sha256 or "")):
        raise DevtoolError("supply --verifier and --verifier-sha256 or a project with verifier approval")
    verifier = root / args.verifier
    if verifier.resolve() != verifier or not verifier.is_file():
        raise DevtoolError("use a canonical executable verifier")
    with verifier.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != args.verifier_sha256:
            raise DevtoolError("unapproved verifier")
    if args.image or args.expected_root:
        if not (args.image and DIGEST.fullmatch(args.expected_root or "")) or args.build_id:
            raise DevtoolError("explicit packages require --image and --expected-root, without --build-id")
        image = root / args.image
    else:
        if not args.config:
            raise DevtoolError("select a configured project or an explicit approved package")
        command = [str(verifier), "--project-root", str(root), "--profile", args.config]
        select = command + ["firmware-candidate"]
        if args.build_id:
            select.extend(["--build-id", args.build_id])
        result = subprocess.run(select, env=external_environment(), capture_output=True, cwd=root)
        if result.returncode:
            raise DevtoolError("no eligible sealed candidate for the selected profile")
        candidate = json.loads(result.stdout)
        key = candidate["release_id"]
        args.expected_root = candidate["manifest_sha256"]
        if (not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]*", key)
                or not DIGEST.fullmatch(args.expected_root) or args.build_id and key != args.build_id):
            raise DevtoolError("invalid candidate identity")
        image = root / os.environ.get("DEVTOOL_OUTPUT_ROOT", "output") / "image" / key
        args.protect = command + ["protect-firmware", "--build-id", key,
                                  "--reference", "delivery-" + args.expected_root]
    if image.resolve() != image or verifier.is_relative_to(image):
        raise DevtoolError("use canonical paths and an independent verifier")
    manifest = image / "manifest.json"
    if manifest.resolve() != manifest or not manifest.is_file() or manifest.stat().st_size > 16 * 1024**2:
        raise DevtoolError("invalid release manifest")
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != args.expected_root:
        raise DevtoolError("unapproved release root")
    purpose = {"deploy": "install", "update": "update"}.get(args.operation, "inspect")
    cmd = [str(verifier), "verify-native", str(image), "--expected-root", args.expected_root,
           "--purpose", purpose, "--show-manifest"]
    if args.existing or args.existing_root:
        if not (args.operation == "update" and args.existing and DIGEST.fullmatch(args.existing_root or "")):
            raise DevtoolError("provide the existing package and approved root for partial updates")
        cmd.extend(["--existing", str(root / args.existing), "--existing-root", args.existing_root])
    proc = subprocess.run(cmd, capture_output=True, env=external_environment())
    if proc.returncode:
        raise DevtoolError("package verification failed")
    doc = json.loads(raw)
    if doc.get("schema") != 2 or json.loads(proc.stdout) != doc:
        raise DevtoolError("verified manifest differs")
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
    except Rejected as exc:
        raise DevtoolError(str(exc)) from None
    if args.action and (args.operation != "update" or args.action not in doc["images"]):
        raise DevtoolError("unknown update image")
    paths = {row["config_digest"]: image / "oci" / key / "payload"
             for key, row in doc["images"].items() if not args.action or key == args.action}
    return spec, paths, private


def operate(args, root, declaration, device, profiles):
    operation = args.operation
    call = {}
    if operation in DELIVERY or operation == "device-check":
        doc, image = verify(args, root)
        if declaration is not None and declaration != doc["deploy"]:
            raise DevtoolError("project deployment declaration differs from approved release")
        declaration = doc["deploy"]
        spec, images, private = specification(doc, image, args, device, profiles)
        if operation == "device-check" or args.plan_only:
            return {"mode": "offline-plan", "release_id": doc["release_id"], "image_checked": True,
                    "manifest_sha256": args.expected_root, "test_only": doc["test_only"],
                    "activation_allowed": False, "services": sorted(doc["services"])}
        if doc["fixture"] or (doc["test_only"] and not args.allow_test_only):
            raise DevtoolError("release not approved for activation")
        if set(spec["required"].get(operation, ())) - set(args.grant):
            raise DevtoolError("missing explicit operation authorization")
        if hasattr(args, "protect"):
            result = subprocess.run(args.protect, env=external_environment(), capture_output=True, cwd=root)
            if result.returncode or json.loads(result.stdout)["manifest_sha256"] != args.expected_root:
                raise DevtoolError("could not protect the approved release")
        call = dict(spec=spec, images=images, files=private if operation == "deploy" else None)
        if args.cache_from is not None:
            call["cache_from"] = args.cache_from
    elif operation not in LEDGER or args.action or any((args.build_id, args.image, args.verifier, args.expected_root,
            args.verifier_sha256, (args.request_id and operation != "cancel-transfer"), args.allow_test_only, args.existing, args.existing_root, args.plan_only)):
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
    session = nullcontext()
    if args.passwd_file or args.ssh_auth:
        auth = (["--passwd-file", args.passwd_file] if args.passwd_file else []) + (
            ["--ssh-auth", args.ssh_auth] if args.ssh_auth else [])
        _, auth_host, _, password = command_options(auth)
        if auth_host is not None:
            session = password_session(host, password, port=port)
    elif "password" in device:
        session = password_session(host, device["password"], port=port)
    common = dict(host=host, root=directory, project=project, port=port)
    with session:
        revision = args.expected_revision
        if operation in {"stop", "start", "rollback"} and revision is None:
            revision = managed.run("status", **common)["revision"]
        return managed.run(operation, expected_revision=revision, request_id=args.request_id,
                           apply=args.apply, plan_sha256=args.plan_sha256, grants=args.grant,
                           service=args.service, tail=args.tail if args.tail is not None else 100, **common, **call)
