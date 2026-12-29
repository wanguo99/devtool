# Changelog

## 0.35.14

Keep the project lock while cancelling host builds, post-build commands and
cleanup tasks. Stop processes in the task group before another invocation
can reuse the output directory. Preserve interactive input and job control.
Read archive progress with or without the byte suffix used by rsync 3.5.2.

## 0.35.13

Reuse the deployment connection for a shared service. Check bind directories before
replacement and allow explicit shared start. A whole install can prepare missing
directories from selected file tasks. Retain the pre-enrollment observer and
project-wide file deployment checks from 0.35.11.

## 0.35.11

Support optional read-only service discovery before enrollment. Check the complete project identity for file-only deployments to registered, unmanaged projects.

## 0.35.10

Allow same-directory profile inheritance and named string choices. Keep baseline fields immutable.

## 0.35.9

Define shared services inside the deployment baseline. Select host-specific settings using the original SSH endpoint and keep the shared project out of the profile list. Replace shared profile references with the module name.

## 0.35.8

Allow deployment profiles to share an independently owned service. Check the verified image ID before installation or update and leave matching containers intact.

## 0.35.7

Clone the selected Git branch with full history. Track additional branches as profiles request them and preserve existing wildcard fetch rules.

## 0.35.6

Keep prepared and recorded commit receipts pending until the coordinator releases all sites.

## 0.35.5

Report reserved and verified services awaiting cross-site commit as pending.

## 0.35.4

Require independent host enrollment checks and accept verification receipts during protected recovery.

## 0.35.3

Route managed services by registry identity and pin resumable uploads and verification to task receipts.

## 0.35.2

Require approval digests for agent submissions and check registered projects and container names before direct changes.

## 0.35.1

Add an optional deployment agent client, resumable content uploads and agent-only profiles.

## 0.35.0

Add `deploy logs --since-start` for per-container start times over SSH, including parallel follow.

## 0.34.0

Allow explicit named external Compose networks. Volumes remain project-local.

## 0.33.0

Artifact destinations now start at the project output root. Migrate existing mappings explicitly. Added optional host post_build, per-task transactional file collection, local Docker export and opt-in deployment verification.

## 0.32.0

Source download and update switch shared Git checkouts to the configured branch. Switching requires a clean checkout and matching origin. Only update fast-forwards existing branches.

## 0.31.0

Load local Docker archives from image/docker/KEY.tar. Remote image paths and file task mappings are unchanged.

## 0.30.0

Build commands now own build options. Removed --debug, --release and implicit BUILD_PROFILE.

## 0.29.0

- Use Compose stop and start --wait for module lifecycle and whole-project restarts.

## 0.28.0

- Support plain file transfers alongside gzip tar package tasks.

## 0.27.0

- Report managed deployment scope, archive progress, image load outcomes and service state changes with timings.
- Summarize file and relative link changes on the target and show explicit cleanup paths.

## 0.26.1

- Run remote file checks and link operations under /bin/sh to avoid login shell variable collisions.

## 0.26.0

- Add remote clean commands, including reverse service ordering and explicit package cleanup.
- Replace loose file mappings with gzip tar packages from the image directory. File tasks declare their own install, update and clean commands, owned directories and optional relative links. Migrate existing configurations before using this release.

## 0.25.1

- Request an SSH terminal for interactive Docker start with terminal input so default and custom detach keys work. Keep pipes and non-interactive commands unchanged.
- Remove the legacy `rm --link` option. Keep `ps -l` for the latest container.

## 0.25.0

- Add `deploy images` for native image listing and optional task-based repository selection over SSH.
- Add `deploy rmi` with explicit image arguments, native options and offline preview.

## 0.24.0

- Keep install and update as project commands. Replace deploy status and clean with ps and rm. Map task names to Docker containers for ps, logs, start, stop, restart and rm over SSH.
- Forward retained logs without filtering. Support follow and tail, including concurrent streams. Start and restart include initializers and inactive containers.
- Use standard Compose labels for updates to independently deployed instances. Drop the custom owner label.

## 0.23.0

- Replace `--build`, `--deploy` and `--config` with `--build-profile` (`-b`) and `--deploy-profile` (`-d`). Existing default selections remain valid.
- Allow independent, temporary profiles for install, update and unscoped task listing. Show the effective build for transfers and retain it in reinstall guidance.

## 0.22.2

- Print one success line per service during restart and update. Report dependency exits only when recovery fails.

## 0.22.1

- Explain ownership conflicts and suggest a manual scene switch only when the observed services match a unique local deployment.
- Group deployment output by stage and report file additions, rsync transfer sizes, skipped services and operation duration.
- During restart or update, restore an originally running client that exited after a selected dependency completed. Keep container identity and ownership checks in place.

## 0.22.0

- Add command and action help, with Chinese descriptions in the CLI.
- List configured sources, build tasks and deploy actions offline. Scoped queries accept a temporary configuration.

## 0.21.5

- Show the action and task together in headings, for example `======== build-hello ========`.

## 0.21.4

- Mark every executed build, clean and distclean task with a plain-text heading before its command runs.

## 0.21.3

- Provide `DEVTOOL_CWD` to local and containerized build tasks for diagnostics relative to the invocation directory. Task working directories and mounts stay unchanged.

## 0.21.2

- Accept a positive `BUILD_JOBS` default in BUILD environment settings. An explicit `--jobs` takes precedence.
- Expose the host build directory as `DEVTOOL_HOST_BUILD_DIR` so tasks can print log paths usable on the controller.

## 0.21.1

- Cancel a containerized build or cleanup by removing its own builder, including when interrupted during creation. Wait for termination before returning to the caller so an immediate retry can acquire project locks.

## 0.21.0

- Add independent file tasks, install-time seeding and explicit updates that preserve existing files. Report missing service requirements before changing a deployment.
- Bind shared directories through `deployment.data_root` with host directory creation disabled in Compose. Replace relative `./data/` binds with explicit data root paths.
- Show file task selection and required paths in offline previews.

## 0.20.0

- Probe readiness every second during startup while retaining a five-second steady-state interval.

- Preserve the initial running state of a dependent service that exits during an update of its dependencies.

- Remove the retired OCI delivery pipeline, remote engine setup, transfer journals, plan and manifest helpers and old authentication arguments. Only selected Docker tar archives are sent over rsync.
- Run the test suite and installed wheel in CI using BUILD entries.

- Run remote deployment commands from TOML, transfer resumable tar deltas and preserve stopped services during updates. Remove deployment grants and release restrictions.
- Pass controller user and hostname to build commands.

- Restart only running, owned services in the selected deployment scope.

- Use top-level build, clean and distclean. Define actions and deployment services directly on tasks. Old nested task tables and command suffixes are rejected.

- Dispatch optional distclean commands by task. Full distclean also removes project image output.

- Split project selection into BUILD and DEPLOY entries. Require explicit command actions.
- Execute ordered Bash tasks, collect declared outputs and protect direct Git submodules.

## 0.19.0

- Use config, download, build, deploy and update for component projects. Preview releases offline with --dry-run.
- Seal module builds with a verified complete parent. Repackage eligible targets with build --image-only.
- Stage changes before stopping running instances, preserve stopped instances and skip unchanged updates.
- Use clean with an explicit scope. Component projects no longer expose the generic task graph.

## 0.18.0

- Use command-local `--profile FILE` and `--device FILE` to override saved paths independently. Validate managed bindings before connecting.
- Select a project and device together or separately with `config`. Use `--show` and `--clear` for local selections. Reselect after upgrading.

## 0.17.2

- Support a per-device Ed25519 SSH host key for managed connections from fresh controller accounts.
- Accept device TOML files from ordinary Git checkouts without modifying their permissions. Continue to reject world-writable files and links.

## 0.17.1

- Measure unique firmware layers concurrently and bind managed transfer reservations to the initial target revision.
- Stream verified cache entries to Docker. Remove temporary image archives from staging and retain Docker storage checks.

## 0.17.0

- Move component parameters into the build and image environments. Hash declared image inputs from the primary checkout. Remove runtime directory preparation and manual layer digests.
- Derive managed targets and service mappings from deployment tasks. Use one firmware topology. Support selected private records and generation-specific full updates.
- Require approved roots for reused images and check base identity. Share verification within a command, stream image exports and check remote state before transfer planning.

## 0.16.3

- Allow pure component builds to share the project read lock. Keep build directory writers, other resources and mixed plans exclusive.

## 0.16.2

- Normalize Git source snapshots to 0644 or 0755 before hashing and compiling. Source locks can be restored across checkout umasks. Output and runtime layer verification still checks full permissions.

## 0.16.1

- Resolve build preflight tools in the correct environment. Check host image commands and the container engine without searching PATH for internal actions.

## 0.16.0

- Add component builds with persistent project-selected directories, immutable exports and project-owned image commands.
- Seal and verify schema 2 firmware inside the controller. Remove external verifier options. Use explicit roots for standalone delivery.

## 0.15.6

- Validate optional project firmware service mappings against managed tasks. Keep producer input in the effective TOML and device exports unchanged.

## 0.15.5

- Add optional `deploy --cache-from REMOTE_ROOT` for managed installations. A new transfer may copy matching OCI content from a retired project on the same host and account. The destination verifies and owns its copies, and can resume independently.

## 0.15.4

- Recognize Docker's distinct missing network, volume, container and image responses. Other inspection errors still block deployment.
- Preserve imported image receipts and deployment identity after a failed first activation. An approved recovery can retain matching volumes and data directories for an identical retry.

## 0.15.3

- Bind managed deployment retries to private file names and contents. Verify the activation payload before importing images or writing generation files. Updates retain the installed bindings.

## 0.15.2

- Check effective service CPU affinity under supported system managers when the SSH session is restricted.

## 0.15.1

- Verify portable deployment inputs and run managed Compose transactions against one SSH endpoint.

## 0.15.0

- Add isolated device inputs, scoped project discovery, offline managed task planning and unbound declaration export.

## 0.14.7

- Run binary packaging from an immutable local builder without overwriting shared tags. Fix the build process hash seed for reproducible Python archives.
- Resolve complete Docker source URLs from fixed string defaults before planning downloads or building configurations.
- Share ordered dependency traversal with profile consumers. Each module visits a common transitive source once.
- Allow modules to declare required Git dependencies and bind a build argument to a downloaded image digest. Report missing dependencies before a checkout or command runs.
- Reject unused command parts declared in the selected TOML profile and suggest nearby names. Shared base profiles can still supply optional arguments for other variants.
- Add `fixed = true` to protect a parameter's configured default from command-line overrides.

## 0.14.6

- Resolve source-bound test commands and shared checkout references after TOML overlays. Include additional download dependencies in module and group preparation.
- Expand named argument lists before planning and expose the running engine version as a read-only derived parameter.

## 0.14.5

- Resolve multi-level TOML includes within the project, rejecting cycles and preserving merge order.

## 0.14.4

- Add optional interactive password SSH sessions for cooperating remote adapters and forwarded tasks; no credential storage and no changes to offline plans or default key authentication.
- Unify native SSH command/transfer/remote preparation with the same endpoint-bound session; remove dedicated cross-version peer-adapter migration dispatch.
- Accept owner-controlled, non-world-writable password files from normal Git checkouts, retaining regular-file and no-symlink checks.

## 0.14.3

- Independently approve both portable adapters for explicit migration operations, retaining the ordinary configured task path.

## 0.14.2

- Route an explicitly approved adapter restore-retired operation using the same portable dispatch.

## 0.14.1

- Integrate explicitly SHA-256-pinned portable firmware adapter dispatch without loading project configuration for explicit firmware operations.

## 0.14.0

- Introduce configurable project output roots, safe explicit selection migration, execution output environment and separate durable state and temporary logs. Retain explicit legacy state override and read-only plans.

## 0.13.1

- Install an independently resolved TOML snapshot at both selected profile paths in a prepared workspace.
- Report the Python 3.11 requirement when a consumer reads TOML without `tomllib`.

## Unreleased

- Remove the retired OCI delivery pipeline, remote engine setup, transfer journals, plan and manifest helpers and old authentication arguments. Only selected Docker tar archives are sent over rsync.
- Run the test suite and installed wheel in CI using BUILD entries.

- Restart only running, owned services in the selected deployment scope.

- Use top-level build, clean and distclean. Define actions and deployment services directly on tasks. Old nested task tables and command suffixes are rejected.

- Dispatch optional distclean commands by task. Full distclean also removes project image output.

- Read project configurations from TOML. A profile can include one project-local base and override tables, command arrays and scalars. Use the same reader for client planning and remote preparation, preserving the complete resolved configuration on the target.

- Share Compose cleanup, deployment transaction records and verified revision restoration with project recipes.

- Align onboarding and distribution instructions with hidden local configuration selection, project-owned lifecycle/cleanup scopes, and checksum-verified executable updates; add harmless preview-only lifecycle examples.

- Add numbered configuration selection in terminals, explicit --show/--menu, and a local hidden .devtool.json selection with legacy default compatibility.

- Add an optional task `prepare` declaration for automatic SSH deployment preparation: derive missing target workdirs; install the matching engine and selected JSON/explicit managed files; verify target tools and pull only missing declared dependencies before existing transfers and commands. Preserve user ownership, read-only plans and failure-before-activation. Consume configured engine options in forwarded recipes. Generic builds continue to run local working files without Git revision selection or implicit clone/fetch; cover dirty-source builds in regression tests.

- Add explicit `devtool remote prepare` to create or reuse persistent SSH workdirs and upload the architecture-matching Devtool executable. Group stable naming data in `prefixes`: `workdir` (default `/usr/local`) drives remote preparation; explicitly configured `image`, `container` or other names are exported to local project commands through `DEVTOOL_PREFIX_*` without imposing application naming rules. Export user-scoped variants and origin name/key, include workspace identity and suggested provenance labels in the preparation result, and persist the owner receipt so the remote login never replaces the initiating account. Reject mismatched origin on reuse. Omitted `--workdir` derives a private stable directory below `<prefix>/devtool-workdir/<local-user>`. Verify ELF architecture, release SHA-256 and target bytes, reuse unchanged engines and refuse replacement of unmanaged/modified files. Read-only dry-run does not contact SSH. Application files, image pulls and service activation remain separate.

- Add task/step interruption policies (`terminate` or `drain`) and configurable termination grace. Continue reading output and retaining resource locks while waiting; persist drain/termination state, process results and unknown external outcomes without scheduling automatic retries or recovery. Coalesce duplicate foreground-group signals delivered by the frozen bootloader.
- Correlate verified already-present OCI results from scripted or native shared helpers using step-private, single-use receipts. Preserve distinct skipped, measured and unavailable records; descriptive labels cannot supply counters or outcomes.
- Reset frozen runtime environment for every independent external launch, including nested invocations via Python or shell scripts. Retain original system library paths and packaged helper dispatch.

- Promote config, download, build, deploy, start, stop and update as dedicated engineering commands. Update executes explicit service update_commands; download --refresh fetches existing Git sources or pulls configured images. Optional engineering actions remain configured tasks, not hard-coded primary commands.

- Add config [FILE] to show or validate and change the default configuration symlink. Explicit -c remains a per-invocation override; existing regular JSON files are never overwritten.

- Select independent JSON configurations with -c/--config, or a default devtool.json symlink. Keep the project root separate from the config location, expose selected file/root to local commands, and record the chosen config in plans/history. --project selects a directory only.

- Derive groups from nested task objects, e.g. tasks.core.service; reject redundant groups and module-level cwd fields. Module commands execute from the project root; source.path remains optional and defaults to source/NAME independent of grouping.

- Remove alternate source checkout aliases, legacy backend delegation, and the generated clone compatibility entry. Native source tasks are download/update only, with exactly one canonical checkout path per Git source. Ordinary scripted recipes and explicitly defined task shortcuts remain available.

- Clarify the minimal integration boundary: direct commands for simple operations and independent project-owned scripts for complex operations; no project-wide dispatcher or exhaustive declarative workflow required. Cover mixed direct make/clean and scripted deployment in the native module regression tests.

- Add generic declarative file-presence, fallback, value-map and shell-word defaults, excluded-value conditions and a per-step rsync module label. Configured workflows can select platform/parameter variants without a project task dispatcher; command argv remain explicit and plans read-only. Remove application-specific compatibility examples and integration harnesses from the shared tool; generic fixtures remain.

- Unify Git and Docker source declarations in named `tasks` objects and remove the top-level source catalog. Add task-level `status` for disabled/active selection, listing and dependency validation; `source_dependencies` references other enabled downloadable tasks transitively. Keep intentionally opt-in tasks distinct from disabled tasks.

- Replace TOML project configuration with strict JSON in `devtool.json`, including discovery, init, identity, help, examples and tests. Reject duplicate keys and invalid JSON; no TOML parser or fallback. Use nested objects in `tasks`, with an optional `all` object for coordinated default operation recipes. Preserve execution/task identifiers, fields, plans and the Git/Docker downloaders.

- Add module-oriented `[tasks.NAME]` tables declaring a Git or local source and separate build, clean, deploy and optional lifecycle command lists in one file. Generate native module, group and default operations, including `download` aliases for clone groups, by expanding into the existing source/task graph. Support shared source references and ordinary per-operation task options without requiring a project backend or changing existing task schemas.
- Select native source downloaders with `source.type` (default `git`, explicit `docker` for tagged or digest-pinned images and optional platform). Support declared Git checkout aliases without moving existing repositories, native download alongside delegated clone, and optional single-command argument forwarding for module recipes.
- Add optional `[transfer_history]` settings for a bounded JSON Lines journal of transfers and remote deployment steps. Record exact rsync sent/received protocol bytes, logical transfer statistics, task/source/image labels, targets and outcomes for direct rsync commands, native rsync/OCI staging and forwarded reports from project scripts. Unknown byte counts remain null; concurrent writers use private atomic records and retention without changing deployment exit codes.
- Accept optional `DEVTOOL_TRANSFER` labels from delegated scripts to correlate separate module and endpoint names with the next measured rsync report, including labeled attempts for which counters are unavailable.

## 0.12.0 — Minimal backend delegation

- Add optional `[backend]` with only `command` and `actions`. Delegate business options and module names unchanged, while retaining the normal read-only planner, local preflight, project lock, execution records and JSON result. Existing `[commands]`, typed options and task workflows remain compatible.
- Allow one `[sources]` catalog in the project configuration even when a project backend owns clone/update. Suppress native generated tasks for delegated actions rather than create conflicting tasks; preserve native source behavior for other projects.
- Document the minimal configuration and delegated help; test direct and forwarded arguments (including spaces and multi-value options), engine controls, source layout ownership and configuration conflicts.

## 0.11.0 — Modular engine and adapter boundaries

- Reorganize the flat implementation into CLI, configuration, planning, execution, runtime, artifact, delivery and source packages with narrow responsibilities. Separate parameter resolution, task parsing, subprocess/log handling, OCI archive processing, and transport dispatch.
- Remove the artifact/archive/transport dependency cycle by sharing tree identities and Docker/SSH primitives at their owning boundaries. Preserve lazy optional adapters, schema-1 configuration, plans, operation records, source helper module names and the executable's internal helper protocol.
- Separate fast tests from opt-in integration tests; add package dependency, lazy-loading and legacy source-helper regression coverage. Expand the Python-free packaged executable check to exercise helper dispatch.
- All 76 fast tests passed; all 169 captured example task plans were byte-for-byte unchanged. Real Docker 29.7.2 OCI and full-bundle reload checks, installed wheel execution and the native x86_64 executable smoke test passed.
- Add a fully commented, sshd_config-style project configuration template with actual defaults and selectable capability blocks; document onboarding, package ownership, and the template maintenance workflow.

## 0.10.1 — Literal templates in configured commands

- Support escaped double braces in configured arguments, including Docker's Go templates for container status and diagnostics. Preserve literal data within parameter values without a second pass through the template parser. Keep unknown and malformed placeholders strict.
- Add regression coverage for literal braces, mixed parameters and malformed templates, following the real ARM64 deployment validation.
- Validate all three existing project configurations: 156 task/alias plans and 150 compatibility-command help calls, all application test workflows, real web build artifacts, and isolated SSH/rsync/OCI/offline-image deployment on an actual ARM64 host. Verify test-resource cleanup against the original host inventory. Add an optional repeatable full read-only compatibility matrix.

## 0.10.0 — Offline image sets and existing-project configurations

- Add complete multi-image Docker save/load bundles with archive, tag and candidate identity checks; the real Docker 29.7.2 scratch-image integration passes both incremental OCI and full two-image bundle reload. Add checksum-pinned file caching and repair.
- Add shared task environment defaults and configuration files covering the three existing public CLI surfaces without their old root launcher. Preserve project-specific backend code and operation policy rather than copy private application code into the engine. Document direct migration boundaries and verify template plans.
- 71 unit/CLI tests pass. Rebuilt the portable x86_64 executable and verified it in a Python-free container; all three compatibility configs passed binary/backend help and applicable build-plan smoke checks (61/60/27 configured tasks respectively) without modifying original checkouts.

## 0.9.0 — Configuration-defined workflow branching and recovery

- Add project-specific CLI option mappings (including mutually exclusive constant flags), derived parameter defaults, conditional task dependencies, independently configured command steps and explicit failure/cleanup actions.
- Preserve failed command exit status and log recovery/cleanup separately; ambiguous SSH loss is recorded as interrupted/unknown without automatic recovery.
- 67 unit/CLI tests pass, including platform/profile options, per-step working directories, disabled branch skipping and recovery behavior.

## 0.8.0 — Reusable source and artifact preparation

- Add declarative Git source groups, optional legacy exclusions, pinned new checkouts and fetch-only updates. Missing submodules are initialized without resetting existing checkouts. Local Git fixtures verify dirty worktree and submodule preservation.
- Add required path/tool checks, artifact and Docker image manifests, manifest preflight before task execution, and standalone verified manifest helpers. Add private runtime ELF strip preparation with load-segment identity checks.
- 61 unit/CLI tests passed, including a real compiled ELF strip/execute test. Rebuild the binary and test the internal helpers without a target Python installation.

## 0.7.0 — Self-contained Linux executable

- Package the core and internal helpers as an architecture-specific one-file ELF with an embedded Python runtime. Preserve source-mode execution; use binary self-dispatch and clean system-command library environments when frozen.
- Add reproducible builder scripts using a Debian Bullseye/Python 3.11 baseline, pinned build wheels, SHA-256 output, and x86_64/AArch64 native CI packaging. The local x86_64 portable executable passed an isolated Debian Bullseye test without Python, including configured commands, forwarded arguments, operation history and nested archive helpers. ARM64 artifacts are built by the native-architecture CI job; no live ARM target was modified.
- 53 unit/CLI tests passed. The initial in-container dependency installation stalled; host wheel staging followed by offline installation resolved the build.

## 0.6.0 — Configuration-first command engine

- Make a single `[commands]` table sufficient to use Devtool. Optional project identity is derived from the configuration directory; schema 1 is implicit when omitted. Accept command strings, argv arrays and ordered command arrays.
- Invoke any configured command directly by name, and forward arguments after `--` to the selected single-command task. Existing full tasks, typed parameters, aliases, providers and optional delivery adapters remain compatible. Local command plans do not load the SSH or transfer modules.
- Simplify README and starter configuration; separate advanced capabilities into a reference guide. Add minimal example and 9 configuration-first CLI regression tests (51 total).

## 0.5.1 — Stage 6: real-engine acceptance and polish

- Add an explicit, isolated `test docker` integration task. Docker Server 29.7.2 built two scratch images, saved both as OCI archives, reused an unchanged blob with actual local rsync, and loaded the reconstructed candidate with the original image identity. The fixture tags were removed. No service ran or remote host was contacted.
- Correct the final unterminated log-line truncation record, validate stored record identities and reject nonportable bundle member names during export. The first real delta check treated a metadata-only rsync timestamp change as a retransmission; the corrected test distinguishes data-transfer itemization.
- Unit/CLI tests: 42 passed.

## 0.5.0 — Stage 5: project providers and automation

- Add explicitly enabled project-local providers, configuration validation, direct local `exec`, JSON operation results and migration/bridge examples.
- Add CI across Python 3.11–3.13 and verify the package wheel can be built, installed and used from a separate package path.
- Unit/CLI tests: 39 passed. Three existing project entry points and two read-only build-plan paths exercised without changing their checkout status. No live service deployment performed.

## 0.4.0 — Stage 4: portable and OCI artifacts

- Add deterministic directory bundle export/import, validation of archive paths and links, and manifest-verified atomic import without overwrite.
- Add OCI Docker-save blob staging, rsync reuse, exact inventory reconstruction, image identity verification and protection against unexpected image tags or replacement. Unsupported archive formats are rejected explicitly.
- Unit/CLI tests: 32 passed, including actual local archive round trips and rsync cache reuse. Docker loading and remote execution are tested with fixtures; live engine compatibility remains to be verified.

## 0.3.0 — Stage 3: execution targets and staged transfer

- Add explicit SSH and existing Docker container targets, safe argv rendering and read-only plans.
- Add typed rsync and Registry transfer steps with source/target identity verification, fail-fast staging and no implicit service activation. Local rsync is exercised with real temporary trees; remote protocols are tested using fixtures, not production hosts.
- Unit/CLI tests: 26 passed.

## 0.2.0 — Stage 2

- Add hashed plans, resource locks, private atomic operation records, bounded redacted logs, timeouts and process-group cancellation.
- Add explicit environment-secret references, read-only preflight, artifact identities, history and operation inspection.
- Unit/CLI tests: 19 passed, including real local commands, timeout and Ctrl-C.

## 0.1.0 — Stage 1

- Introduce a Python standard-library CLI and schema-1 TOML configuration, typed parameter overrides, aliases, validated task DAG and deterministic JSON plans.
- Execute local argument-vector commands in dependency order, with project-relative working directories and fail-fast exit codes.
- Include a source-tree entry point, installable package metadata, self-hosted tasks and example configuration.
