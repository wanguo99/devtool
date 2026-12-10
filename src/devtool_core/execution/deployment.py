"""Version history and resumable transactions for one deployed Compose project."""
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import json
import os
import re
from pathlib import Path
import time
import uuid


class Ledger:
    def __init__(self, directory, identity, *, write_json, prepare_directory, keep_rollback=None):
        self.directory = Path(directory)
        self.path = self.directory / "ledger.json"
        self.identity = identity
        self.write_json = write_json
        self.prepare_directory = prepare_directory
        self.keep_rollback = keep_rollback

    def read(self, *, missing=False):
        if self.directory.is_symlink() or self.path.is_symlink():
            raise ValueError("Symbolic deployment ledger")
        if missing and not self.path.exists():
            return None
        doc = json.loads(self.path.read_text())
        if doc.get("schema") != 3 or doc.get("identity") != self.identity:
            raise ValueError("Deployment ledger uses a different runtime definition")
        if "generation" in doc and not re.fullmatch(r"[0-9a-f]{32}",str(doc["generation"])):
            raise ValueError("Invalid deployment generation")
        if doc.get("state") not in ("READY", "STOPPED", "PENDING", "STAGED", "UNKNOWN", "DESTROYED", "EMPTY", "DETACHED", "PURGED"):
            raise ValueError("Invalid deployment state")
        return doc

    @contextmanager
    def lock(self):
        self.prepare_directory(self.directory.parent)
        self.prepare_directory(self.directory)
        fd = os.open(self.directory / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def write(self, doc):
        self.write_json(self.path, doc)

    def event(self, doc, operation, token, outcome):
        doc["history"].append({"operation": operation, "token": token, "outcome": outcome,
                               "time_ns": time.time_ns()})

    def reserve(self, operation, token, selection, actual):
        doc = self.read(missing=True)
        if operation == "deploy":
            if (doc is not None and doc["state"] not in ("EMPTY","PURGED")) or actual is not None:
                raise ValueError("A deployment already exists; clean it before installing another one")
            if doc and doc["state"]=="PURGED":
                # Preserve the old generation without carrying its historical
                # image references into the new deployment.
                retired=doc["generation"]
                receipt_path=self.directory/"purge-receipt.json"
                if receipt_path.is_symlink() or not receipt_path.is_file():
                    raise ValueError("Missing prior generation retirement receipt")
                receipt=json.loads(receipt_path.read_text())
                if receipt.get("generation")!=retired or receipt.get("identity")!=self.identity:
                    raise ValueError("Prior generation retirement receipt differs")
                self.write_json(self.directory/"retired-generations"/(retired+".json"),{**doc,"retirement_receipt":receipt})
                doc=None
            doc = doc or {"schema": 3, "identity": self.identity, "state": "STOPPED",
                   "current": None, "previous": None, "pending": None, "history": [], "stable": {}}
            doc["state"]="STOPPED"
            doc["generation"]=uuid.uuid4().hex
        elif doc is None or not doc["current"]:
            raise ValueError("No deployment is recorded; deploy it first")
        if doc["state"] == "STAGED" and operation == "start":
            self.assert_actual(doc, actual, "STOPPED")
            staged = doc["pending"]
            doc["pending"] = {**staged, "token": token, "event": "start", "prior_state": "STOPPED", "phase":"TRANSFER"}
        else:
            allowed = ("READY","STOPPED","DETACHED") if operation=="start" else ("READY","STOPPED")
            if doc["pending"] or doc["state"] not in allowed:
                raise ValueError("Unfinished/unknown or detached deployment; inspect status or start before further operations")
            if operation not in ("deploy","stop"):
                self.assert_actual(doc, actual, doc["state"])
            if operation == "rollback":
                previous = doc["previous"]
                if not previous or previous not in doc["stable"]:
                    raise ValueError("No previous stable deployment")
                selection = doc["stable"][previous]["roles"]
            doc["pending"] = {"operation": operation, "event": operation, "token": token,
                              "selection": selection, "prior_state": doc["state"], "phase":"TRANSFER",
                              "previous": doc["previous"] if operation == "rollback" else None}
        doc.setdefault("generation",uuid.uuid4().hex)
        doc["state"] = "PENDING"
        self.event(doc, operation, token, "reserved")
        self.write(doc)
        return doc

    @staticmethod
    def assert_actual(doc, actual, state):
        if not actual or actual["state"] != state or actual["images"] != doc["current"]["runtime"]["images"] or actual["compose_sha256"] != doc["current"]["runtime"]["compose_sha256"]:
            raise ValueError("Actual deployment differs from stable ledger; inspect status")

    def pending(self, token):
        doc = self.read()
        if doc["state"] != "PENDING" or not doc["pending"] or doc["pending"]["token"] != token:
            raise ValueError("Deployment transaction is not reserved by this operation")
        return doc

    def unchanged(self,doc,selection):
        if not doc.get("current") or doc["pending"]["operation"]!="update" or not selection:
            return False
        existing=doc["current"]["roles"]
        if any(role not in existing or any(row.get(k)!=existing[role].get(k) for k in ("version","id","ref")) for role,row in selection.items()):
            return False
        pending=doc["pending"]
        doc["state"]=pending["prior_state"]
        self.event(doc,pending["event"],pending["token"],"unchanged")
        doc["pending"]=None
        self.write(doc)
        return True

    def stage(self, doc, selection):
        doc["pending"]["selection"] = selection
        doc["pending"]["phase"]="STAGED"
        doc["state"] = "STAGED"
        self.event(doc, doc["pending"]["event"], doc["pending"]["token"], "staged")
        self.write(doc)

    def activating(self,doc):
        doc["pending"]["phase"]="ACTIVATING"
        self.write(doc)

    def recover(self,actual,*,apply=False):
        doc=self.read()
        pending=doc["pending"]
        if not pending or doc["state"] not in ("PENDING","UNKNOWN") or pending.get("phase")!="TRANSFER":
            raise ValueError("Only a provably unactivated reservation can be cancelled; reconcile activated/unknown services manually")
        if doc["current"]:
            self.assert_actual(doc,actual,pending["prior_state"])
        elif actual is not None:
            raise ValueError("Unexpected deployment exists; cancellation refused")
        result={"mode":"apply" if apply else "preview","token":pending["token"],
                "operation":"cancel unactivated reservation",
                "requires":"Original client and its transfer processes must be stopped before apply"}
        if apply:
            self.event(doc,"recover",pending["token"],"cancelled-before-activation")
            doc["history"][-1]["selection"]=pending["selection"]
            if pending["event"]=="start" and pending["operation"] in ("update","rollback"):
                doc["state"]="STAGED";pending["phase"]="STAGED"
            else:
                doc["state"]=pending["prior_state"] if doc["current"] else "EMPTY"
                doc["pending"]=None
            self.write(doc)
        return result

    def complete(self, doc, runtime, selection, *, runtime_tree=None):
        doc = deepcopy(doc)
        pending = doc["pending"]
        operation = pending["operation"]
        if operation in ("deploy", "update", "rollback"):
            if runtime["state"] != "READY":
                raise ValueError("Candidate did not reach ready state")
            roles = {**(doc["current"]["roles"] if doc["current"] else {}), **selection}
            if operation == "rollback":
                stable = doc["stable"][pending["previous"]]
                if runtime["images"] != stable["runtime"]["images"]:
                    raise ValueError("Rollback runtime identities differ")
                displaced=doc["current"]
                doc["current"] = {**stable, "runtime": runtime}
                keep = self.keep_rollback is None or self.keep_rollback(displaced, stable)
                doc["previous"] = displaced["key"] if keep else None
            else:
                key = uuid.uuid4().hex
                previous = doc["current"]["key"] if doc["current"] else None
                doc["current"] = {"key": key, "roles": roles, "runtime": runtime, "previous": previous}
                doc["stable"][key] = doc["current"]
                doc["previous"] = previous
        elif operation == "stop":
            if runtime["state"] != "STOPPED":
                raise ValueError("Services did not stop")
        else:
            self.assert_actual(doc, runtime, "READY")
        keep={doc["current"]["key"],doc["previous"]}
        doc["stable"]={key:value for key,value in doc["stable"].items() if key in keep}
        doc["state"] = runtime["state"]
        if operation=="start":
            doc["current"]["runtime"]=runtime
            doc["stable"][doc["current"]["key"]]=doc["current"]
        if pending["prior_state"]=="DETACHED" and operation=="start":
            doc.pop("detached",None)
        if runtime_tree is not None:doc["runtime_tree"]=runtime_tree
        self.event(doc, pending["event"], pending["token"], "committed")
        doc["history"][-1]["current"]=doc["current"]["key"]
        doc["history"][-1]["versions"]={k:r["version"] for k,r in doc["current"]["roles"].items()}
        doc["pending"] = None
        self.write(doc)

    def fail(self, doc, reason):
        # A subprocess failure is not evidence of successful recovery.
        if not doc.get("pending"):
            doc=self.read()
            if not doc.get("pending"):
                return
        doc["state"] = "UNKNOWN"
        doc["pending"]["error"] = reason
        self.event(doc, doc["pending"]["event"], doc["pending"]["token"], "unknown")
        self.write(doc)


def retire_deployment(ledger, state, archive_root, *, prepare, lock, verify_tree, apply=False):
    """Journal a cleanup plan, remove its stopped resources, and archive the deployment."""
    from ..runtime import compose

    doc = ledger.read(missing=True)
    pending = (doc or {}).get('pending') or {}
    resuming = pending.get('phase') == 'RETIRING'
    plan = pending['plan'] if resuming else prepare(doc)
    inventory = plan['inventory']
    result = {'operation': 'clean', 'remove_containers': sorted(row['name'] for row in inventory['containers'].values()),
              'remove_networks': sorted(inventory['networks']), 'preserve_volumes': sorted(inventory['volumes'])}
    if not apply:
        return {'mode': 'preview', **result}
    if not doc and not (plan['tree'] or inventory['containers'] or inventory['networks']):
        return {'state': 'EMPTY', 'unchanged': True, **result}

    generation = doc['generation'] if doc else uuid.uuid4().hex
    archive = archive_root / generation
    if archive.resolve()!=archive or (archive.exists() and not resuming):
        raise ValueError('Deployment archive already exists')

    with lock():
        if ledger.read(missing=True) != doc:
            raise ValueError('Deployment changed during cleanup planning')
        if not resuming:
            if prepare(doc) != plan:
                raise ValueError('Cleanup plan changed')
            if not doc:
                doc = {'schema': 3, 'identity': ledger.identity, 'generation': generation,
                       'current': None, 'previous': None, 'history': [], 'stable': {}}
            pending = {'operation': 'retire', 'event': 'retire', 'phase': 'RETIRING',
                       'token': uuid.uuid4().hex, 'plan': plan, 'completed': [], 'selection': {}}
            doc['pending'] = pending
            doc['state'] = 'PENDING'
            ledger.write(doc)
        completed = pending['completed']
        if 'containers' not in completed:
            # Reconstruct ordering for records created by the older controller.
            services = plan.get('services')
            if services is None:
                services = json.loads((state / "compose.yaml").read_text())['services'] if inventory['containers'] else {}
            compose.remove_containers(services, inventory['containers'], resume=True)
            completed.append('containers')
            ledger.write(doc)
        for row in inventory['containers'].values():
            if compose.inspect('container', row['name'], missing=True):
                raise ValueError('Container reappeared during cleanup: ' + row['name'])
        for name, row in inventory['networks'].items():
            compose.remove_network(name, row['identity']['Id'], resume=True)
        ledger.prepare_directory(archive)
        if state.exists():
            verify_tree(state, plan['tree'])
            state.rename(archive / 'runtime')
        if plan['tree']:
            verify_tree(archive / 'runtime', plan['tree'])
        ledger.write_json(archive / 'receipt.json', {
            'schema': 1, 'generation': generation, 'identity': doc['identity'],
            'volumes': inventory['volumes'], 'networks': inventory['networks'],
        })
        ledger.event(doc, 'retire', pending['token'], 'archived')
        ledger.write(doc)
        ledger.path.rename(archive / 'ledger.json')
    return {'state': 'RETIRED', 'archive': str(archive), **result}
