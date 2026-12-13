# Devtool source architecture

Devtool is a project-neutral task engine. Application build and rollout policy belongs in the application's own configuration and scripts. The engine exposes a stable command-line/operation-plan interface while keeping its Python implementation modular.

## Repository layout

```text
devtool                         Source-checkout launcher
devtool.toml                    This repository's own engineering tasks
src/devtool_core/
  model.py                      Shared configuration and plan contracts
  profile.py                    TOML overlays, command parts, source-bound tests and resolved snapshots
  cli/                          CLI syntax, command dispatch and internal helpers
  config/                       TOML discovery, schema, options, task parsing
  planning/                     Task dependency graph, parameter resolution and override checks
  execution/                    Plan orchestration, subprocesses, logs and state
  runtime/                      System-command environment, SSH/Docker adapters
  artifacts/                    Identities, manifests, archives, fetch and ELF strip
  delivery/                     Transfer plans, rsync, registry, OCI and image bundles
  sources/                      Source group expansion, Git checkout and Docker pull recipes
  transport.py, manifest.py     Source-mode helper compatibility entry points
tests/
  unit/                         Fast offline unit and local CLI regression tests
  integration/                  Opt-in real Docker and existing-project checks
examples/
  projects/                     Existing-project compatibility configurations
  simple/, provider/, bridge/   Independent configuration examples
templates/                      Copyable project configuration template
packaging/                      Pinned executable build environment and entry point
scripts/                        Build and distribution smoke-test scripts
docs/                           Public usage, architecture and acceptance evidence
dist/                           Generated wheel/executables (not source-controlled)
```

## Responsibilities and dependencies

| Area | Owns | Does not own |
| --- | --- | --- |
| `model.py` | Configuration/plan data contracts, shared validation primitives | IO, CLI, external processes |
| `config/` | Select TOML and independently resolve the project root; validate identity, parameters, targets, commands, tasks; enable reviewed providers; assemble the task graph | Running commands or preparing releases |
| `planning/` | Topological ordering, per-plan parameter resolution and template rendering, argument vectors, artifact paths, conditional steps | Command execution; SSH connections |
| `execution/` | Preflight, task sequence, process groups, bounded redacted logs, resource locks, recovery, persisted outcomes, Compose release and cleanup transactions, optional transfer-history journal | Project deployment policy and transfer protocol implementations |
| `runtime/` | Source/frozen helper commands, subprocess environment, SSH and Docker command adapters | Task graph, record lifecycle, archive formats |
| `artifacts/` | File/tree identities, portable directory archives, verified manifests, pinned cache files, ELF stripping | Remote transport, service activation |
| `delivery/` | Translate transfer declarations into helper argv; stage and verify rsync files or registry/OCI/offline images | Activation, application migrations or rollback policy |
| `sources/` | Expand Git/Docker source groups into ordinary tasks; validate checkout paths and image references; clone/fetch and initialize missing submodules; Docker pull | Resetting existing user checkouts or running application code |
| `cli/` | Parse arguments, choose a project/task, invoke planning/execution or explicit helper commands, present output | Domain implementation details |

Declared Compose projects can reuse the runtime's container and network cleanup and revision restoration operations. The execution layer keeps the deployment ledger and the cleanup journal. The project supplies the service names, dependency graph, version data, data-retention policy, and readiness callback. These modules use the existing project commands and do not add commands or configuration fields.

The normal flow is:

```mermaid
flowchart TD
    CLI["CLI"] --> Config["Configuration loader"]
    Config --> Model["Shared model"]
    Config --> Graph["Task graph"]
    Config -. source declarations .-> Sources["Source groups"]
    CLI --> Planner["Planner / parameter resolver"]
    Planner --> Graph
    Planner --> Model
    Planner -. explicit transfer .-> Transfer["Transfer argument planning"]
    CLI --> Runner["Plan runner"]
    Runner --> Process["Process execution / preflight"]
    Runner --> State["Operation state / logs"]
    Runner -. declared outputs .-> Artifacts["Artifact identities / manifests"]
    Process --> Runtime["Runtime / system command adapters"]
    Transfer --> Runtime
    Artifacts --> Runtime
    CLI -. named helper .-> Delivery["Delivery adapters"]
    Delivery --> Artifacts
    Delivery --> Runtime
    Sources --> Runtime
```

Arrows represent implementation dependencies or explicit calls, not automatic deployment steps. The runtime has no dependency on the configuration, planning or execution layers. Directory identity and archive validation no longer import the staging transport. Docker image identity is shared at the runtime boundary instead of being implemented by the registry adapter. OCI archive validation/reconstruction is separate from Docker save/load and SSH transfer. Source declarations are distinct from Git execution.

The explicit remote workspace preparation CLI (`cli/remote.py`) reads the selected project identity and configured prefix without loading providers, then delegates native architecture selection, verified executable installation and remote directory ownership to `runtime/remote_workspace.py`. The common prefix map is decoded by `config/prefixes.py`. `runtime/naming.py` resolves the original local account, safe user key and prepared-workspace receipt. Planning exports literal and user-scoped prefixes (`DEVTOOL_PREFIX_*` and `DEVTOOL_USER_PREFIX_*`) and origin metadata to local commands, without defining application-specific image/container roles, labels or deployment policy. Plans for ordinary projects without configured prefixes or a prepared-workspace identity remain unchanged. The native SSH/transfer adapters still use their declared target paths; preparation can be explicitly ordered before them.

Configured task `prepare` is decoded by `config/preparation.py` into the ordinary first transfer of a task. `delivery/planning.py` renders its target, file list and dependencies into the existing transport helper protocol. `delivery/bootstrap.py` handles the management bundle and verified target prerequisites, reusing `runtime/remote_workspace.py` for engine and ownership installation. This keeps deployment preparation explicit, ordered before artifact transfers and commands, and independent of application-specific build/deployment policy. The shared profile reader checks declared Git requirements and binds build image digests before preparing a configuration snapshot. The snapshot carries ordinary dependency lists and argument arrays. Build operations do not read Git remote revisions or implicitly download sources.

The optional transfer history settings travel through the shared project/plan contracts. Planning annotates explicitly configured transfers and uses the runtime's rsync command adapter for direct client arguments. The execution layer observes rsync reports from the normal process output independently of the bounded log, redacts record metadata, and owns JSON Lines retention, locking and atomic publication. A private execution-only helper receipt correlates verified OCI skips with forwarded JSON results; the protocol resides in `runtime/transfer_receipts.py` and does not let labels supply outcomes or byte counts. Transport helpers do not depend on the journal or configuration loader; ordinary local-only plans remain independent of delivery adapters.

Local-only projects do not load the remote delivery, Docker, SSH or Git execution modules to produce a plan. Optional features are imported at their explicit boundaries. The architecture regression tests check this in a fresh process and reject upward package dependencies.

Module leaves under the `tasks` hierarchy (the only source catalog; ancestor objects are groups, inline `source` and per-operation `*_commands`) are flattened and expanded in `config/modules.py` into the existing source catalog and ordinary `action.module` / `action.group` tasks. Type-specific source task generation (Git helper or Docker pull), dependency ordering, preflight, transfer accounting and execution stay shared; no project-specific backend is needed and no new task executor is introduced. Short operations can be literal argv arrays; complex build and deployment transactions can be individual project-owned scripts. Their inner business logic and options remain opaque to the engine. A project does not need a parallel action selector or scheduler, and need not model every business conditional as an engine feature.

## Extending the engine

- Configuration schema or custom flags: start in `config/` and `cli/arguments.py`; add a configuration and plan regression test.
- Task ordering, conditional execution, or templating: use `planning/`; keep plans read-only and parameter resolution per-plan.
- Command/log/timeout behavior: use `execution/process.py` and `execution/preflight.py`; keep task orchestration in `execution/runner.py`. The process loop observes signals while streaming output; the runner persists drain/termination progress and holds plan locks until it returns.
- New transport: keep argument planning in `delivery/planning.py`, protocol implementation in `delivery/`, and helper dispatch in `cli/transport.py`. Shared OS/SSH/Docker operations belong in `runtime/`; reuse artifact validation rather than importing a different transport for utility functions.
- Source or artifact preparation: use `sources/` or `artifacts/` respectively. Keep these usable without importing application operations.

The configuration selection has separate root and file paths. Default symlinks and explicit -c never change project-relative paths; local recipes receive the selected config path and root, and the serialized plan records the config. The project configuration is now exclusively JSON; the task field schema, public operation CLI, serialized plans/history and helper command names retain their existing meanings. `python -m devtool_core.transport`, `python -m devtool_core.manifest`, `python -m devtool_core.sources` and the packaged executable's `_internal` helper names remain valid for old source-mode and remote plans. The internal Python implementation modules are not a supported application API; their import paths were reorganized in 0.11.0. Project providers should use the documented configuration-fragment contract rather than importing implementation modules.

## Regression checks

From the repository root:

```sh
./devtool test               # unit, CLI, architecture, Git/ELF fixtures
./devtool test docker        # opt-in isolated real Docker save/load and OCI test
./devtool build binary      # native architecture executable
./devtool test binary       # run executable in a Python-free container
./devtool build wheel
```

Use the [three-project compatibility matrix](validation.md) for packaged-binary integration with existing application checkouts. It is read-only and does not deploy or replace their launchers.

Local output path validation is shared by configuration selection and execution in `runtime/output.py`; this is the only runtime import for configuration. Resolution is read-only; execution and explicit selection record a workspace/user marker.
The optional firmware dispatch module (`cli/firmware.py`) verifies a portable
adapter against independently supplied SHA-256 and caches verified bytes
privately. It does not implement product manifests, SSH policy, Compose
topology, or lifecycle logic. The explicit adapter entry point is not consulted
on ordinary configured task plans.

Device binding is opt-in. The configuration layer validates the project
contract and reads private files separately. Planning resolves public leaves
and keeps file bytes separate. The CLI selects this route before authentication.
Ordinary task planning rejects unbound managed targets.

The managed delivery controller sends a short-lived standalone worker over SSH. The worker owns target locking, checks, activation and recovery. No project module is installed on the target. Optional device host keys stay on the controller and are scoped to the selected SSH endpoint for the duration of the command.

The controller measures distinct authenticated layers with up to four threads and charges repeated layers per image. A lightweight revision read precedes measurement. A real transfer checks that revision and reserves the request under the target lock in one round trip. Read-only probes do not reserve transfers. Activation repeats preflight checks under a new lock, reuses digest checks only within that invocation and streams tar members through Docker stdin. The ledger stores no cache verification approvals.

## Component execution boundary

The loader compiles `firmware.members` once into module tasks and typed
relationships. The planner resolves paths and parameters, preserving the
actual component command in the operation plan. The runner dispatches the
internal component helper with a private per-operation plan. It freezes
Git working files, serializes writers by canonical path, launches the
compiler without network access and publishes a new target by rename.
Image actions execute trusted project commands on the controller against
the same frozen checkout. Declared files provide the runtime digest.
A verification context can share validated results within one command.
It checks filesystem identities before reuse and expires with the command.
The controller never searches prior target receipts to skip compilation.
The persistent build directory belongs to the component.

The artifact layer inventories immutable files and checks every referenced
OCI member within a schema 2 release. It has no transport dependency.
The managed CLI verifies the independent approval before planning delivery.
Runtime state, release references and retirement journals live separately
from component directories. A failed or incomplete latest batch cannot
implicitly select an earlier release.
