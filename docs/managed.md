# Managed Compose transactions

Use an independently approved release and controller, one explicit SSH target
and an absolute instance directory. The controller uses Python 3.11+ or the portable binary. The target needs Python 3.10+, rsync,
Docker Compose v2 with the wait option and iproute2. The controller passes
the packaged standard-library worker to Python over SSH stdin and checks
its digest. No engine is installed on the device. SSH and rsync use the
same host-key checks and endpoint-bound authentication session.

## Inputs and scope

The controller constructs a specification from the verified release and
selected device. The worker receives the Compose service graph, container
names, config digests, readiness commands, one-shot service names and
per-operation grant requirements. It never interprets component-specific
options. The project and all selected images need to be trusted to operate
the host. Approved device access and host networking can grant broad rights.

Each service must select a named bridge with explicit non-overlapping IPAM
subnets, isolated networking or explicitly permitted host networking.
A service can bind a device directory below `/dev` at the identical
container path with explicit `:ro` or `:rw`. The directory must exist
without symlinks. Bind creation is disabled. The project must require
explicit grants for deploy, update, start, rollback, recover and
restore-retired when using these mounts.

The worker checks host routes, existing Docker bridges, reserved networks,
available CPU affinity, occupied CPU sets, device paths, free space,
container names and project ownership before preparing a transfer.
An inspect failure counts as an absent resource only for Docker's explicit
missing-resource response naming the requested object. Other failures
identify the resource type without echoing the command or its output.
The capacity report specifies the storage scope. Without a storage
declaration only the Docker API root and instance filesystem are measured.
With a declaration, the worker compares the daemon ID, driver, driver type,
runtime revision and Docker root, requires the additional declared storage
roots to be accessible and checks each filesystem. Extra paths are operator
attestations. The worker does not independently discover the runtime daemon's
configuration. The instance reserves missing cache bytes and its free-space
floor. Docker storage still accounts for import bytes and logical layer
contents. When both share a filesystem the check adds these requirements.
The worker streams the image to Docker without creating a temporary tar.
It hashes cached members again during activation and checks the opened
files against those identities before and after copying. A failed import
or changed file stops activation. Inspect status before recovery. Allow additional headroom for store-specific overhead.

When private inputs are present, the controller sends per-file digests of
their paths and contents during preflight and reservation. Only activation
carries the files. The worker verifies them against the reservation before
writing a generation. Use read-only mounts such as
`./secrets/input.json:/run/secrets/input.json:ro`. The ledger records file
checksums for consistency. A complete update binds the selected private files to its own generation.
A partial update requires them to match the active generation. Rollback
uses the files of the restored generation. Named volumes and `./data/<name>` directories persist across releases.
Components own data migrations and backup compatibility. A one-shot service
can initialize shared data before dependents start. Explicit log requests apply
literal redaction of private input values. Components must still keep
sensitive information out of logs.

## CPU placement

A task normally uses CPUs within its SSH process affinity. A login and the
Docker daemon can both have narrower affinity than containers created in
separate systemd scopes. For a request outside login affinity, require the
local root-owned Docker socket, a rootful systemd daemon on cgroup v2, an
available cpuset controller and a readable effective CPU set for
`system.slice`. No remote context or environment override is eligible.
The worker pins the container parent to that verified slice, rejects
conflicts with other containers and rechecks the effective CPU assignment
and actual scope of each long-running service after startup. No CPU count
alone can widen the allowed mask. A missing or ambiguous observation
prevents readiness.

## Operations

* **deploy** probes resources and reserves a request ID in an empty,
  private directory. The controller sends missing content-addressed OCI
  entries using rsync. The worker checks hashes, imports images, renders
  Compose with fixed image identities, waits for readiness and records
  exact resource identities. Reusing a request ID requires identical
  specifications, image inventories and private files. A matching completed
  request returns a replay receipt.
* **status** reports the ledger revision, current and previous release roots,
  observed state, outstanding transfer and pending action. **logs** accepts
  an optional service name and a bounded tail count. Read-only queries do
  not create an instance.
* **stop**, **start** and **rollback** check the expected revision. An
  **update** preserves the prior running or stopped state as described below.
  A stopped rollback stages the previous generation. Staging alone does
  not prove service readiness.
* **recover**, **clean --remote --instance**, **clean --remote --cache**, **clean --remote --images** and
  **restore-retired** first return a plan. Review it, then supply
  `--expected-revision`, `--plan-sha256` and `--apply`. The worker
  recomputes the plan under the target lock. Retiring requires a stopped
  instance. The worker removes the recorded containers and networks by ID
  and preserves data and volumes. Restoration uses the retirement receipt
  and verified retained resources. Cache and image cleanup preserve
  current, staged, previous and retired selections.
* On a connection loss, inspect **status** before taking action. A reserved
  transfer may be resumed using the same request ID and verified inputs
  after the original client and rsync have stopped. **cancel-transfer**
  requires the matching request ID, revision and explicit apply. It keeps
  received files. A pending activation needs a reviewed recovery plan.
  Finish or cancel outstanding transfers with their original controller
  before upgrading. The request signature binds the selected private files.
* When the first activation fails, review **recover** and apply the matching
  plan. Recovery removes only the verified containers and networks and
  preserves volumes and application data. An empty instance with a failed
  deployment receipt accepts a new request ID only for the same release,
  image inventory, device specification and private files. Volumes that
  were never created can be created during the retry. A missing, replaced
  or unowned recorded volume or data directory blocks the retry. Inspect
  incomplete ownership records manually before taking further action.

Operations serialize under a target-user lock. Mutating the Docker daemon
outside the managed path or running competing controllers under other host
accounts can invalidate ownership checks. Unknown resources are never
adopted. No global prune or automatic retries run. Existing deployments
under a different protocol require their original approved tooling.

## Online update

Reserve a maintenance window for the entire instance. Run `update` against
the same project and topology as the installed release. The worker checks
the current resource identities and observed state, private files, image
bindings, placement, capacity and operation grants. A partial update must
preserve private inputs and the image of each omitted service.

| Initial state | Effective change | Result |
| --- | --- | --- |
| `READY` or `STOPPED` | None | Same generation and revision, no transfer or restart |
| `READY` | Yes | Prepare while running, stop, switch, check health, return to `READY` |
| `STOPPED` | Yes | Stage the candidate in `STAGED` and leave services stopped until `start` |

A new manifest digest alone does not require a restart. The worker compares
the full effective declaration, including service image config IDs, deployment
constraints and private file digests. The receipt reports the requested
manifest in `requested` and the running or stopped generation in `current`.
A no-op returns `unchanged: true`. Reusing a completed request with identical
inputs returns `replayed: true` and the latest status. Use `recover` to
review cancellation of a staged generation before proposing a replacement.

A live change requires update, stop, start, rollback and recovery grants
for both generations. During preparation the worker reserves the request,
reuses verified image bindings, transfers missing content and validates
the candidate Compose file. It rechecks the reservation, resources and
active generation before stopping. Each switch phase records a new revision
and retains the original generation until readiness checks pass. Only then
does the original generation become `previous`.

After an interruption, run `status`. Resume a reserved transfer with the
same request ID and inputs. A pending switch exposes `pending_request`
and `pending_phase` (stopping, starting or restoring). Inspect service and
data state before reviewing `recover`. Unknown outcomes and failed recovery
remain pending. A definite stop failure can restore the original generation
after ownership checks. Once activation begins, automatic restoration is
limited to generations without declared persistent storage, writable
mounts, image volumes, privileged containers or device access. Review
external data dependencies separately. A successful automatic restoration
still returns a failed update and identifies the restored release. Recovery
does not undo database migrations or restore volume contents.

## Reuse a retired instance's OCI cache

When installing a different managed project on the same SSH endpoint,
name one retired instance explicitly. Supply its absolute instance root.
The worker finds the private cache below that root.

```sh
./devtool deploy --profile project.toml --device host.toml \
  --cache-from /srv/previous-instance --request-id install-2
```

This option is specific to managed `deploy`. All normal package approval,
device, grant, capacity and activation checks apply. Offline plans only
check path syntax. A probe never copies files. Without this option the
worker never searches for other projects.

The source and destination must have separate roots and project names.
Use a trusted login account. Processes running as that account share its
permissions. The worker requires a private source directory, ledger and
cache owned by the target user. The ledger must describe that root in
`RETIRED` state without outstanding work. Only single-link regular files
named by the retirement receipt and needed by the approved image inventory
are eligible. Missing entries use the ordinary transfer. An unsafe file or
an incorrect length or SHA-256 blocks preparation. The source stays read-only.

The worker reserves the transfer, copies and verifies entries into the
destination's independent cache, then saves the reduced transfer list
before rsync. Budget for the full local cache and import space. The
activation receipt reports `cache_from_bytes` for the saved copies and
`rsync_bytes` for the transport. A cache hit still requires image import
when the approved tag is absent.

After an interruption, inspect `status`. Once the original process and
transfer have stopped, resume the same request with identical deployment
inputs or review `cancel-transfer`. A reserved transfer uses its recorded
list without reopening the source. An interruption during local copying
can leave the full list reserved. Cleanup and restoration remain local to
each instance.


## Isolated integration test

Run `PYTHONPATH=src python3 -B tests/integration/managed_compose.py --run`
on a dedicated Docker host with a static C compiler. The test builds a unique
scratch image, saves it, removes its own tag, imports it through the worker
and verifies the lifecycle through retirement and restoration. By default it
also imports the image into a second project entirely from the retired cache
and restores the original instance. The container
uses isolated networking without bind mounts. Only objects with the generated
fixture label are eligible for final cleanup. The test uses local request and
file delivery in place of SSH and rsync.

To exercise network and volume ownership, add `--subnet CIDR` after checking
host routes, interface addresses, neighbors and Docker allocations. Select
an unused /26 within 172.16.0.0/12. The test creates an internal bridge and
two private named volumes. An isolated one-shot service writes both volumes
before the long-running service verifies their contents through read-only
mounts. Cleanup checks the generated project, role and owner labels.

## CLI

Use `--profile PROJECT` for the latest eligible release of the current component
project. Use `--build-id` for an explicit sealed batch. Independent delivery
requires `--image DIR --expected-root SHA` from an approved source. The
controller verifies the sealed declaration and OCI inventories before
contacting a target. Verify the controller distribution independently.
Do not take trust inputs or executable verification code from a bundle.

```sh
./devtool deploy --profile project.toml --device host.toml --dry-run
./devtool status --profile project.toml --device host.toml
```

Use `--dry-run` to verify the actual local release offline. The target is never contacted and hardware and capacity remain unchecked. To perform a deployment supply required
`--grant NAME` options separately. A test-only release additionally needs
`--allow-test-only`. Authentication accepts `--ssh-auth key`,
`--ssh-auth password` or a controller-local `--passwd-file`. Without explicit
authentication the selected device password or SSH default is used.
A ledger action without a project uses `--instance-root` and
`--instance-project`. Independent partial package verification requires
`--existing DIR --existing-root SHA` for the approved base. An update
can select one named member, provided omitted images retain their identity.
