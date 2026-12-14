# Configuration reference

Devtool discovers the project root using an `output/.profile.toml` selection or `devtool.toml` in the current directory or an ancestor, or an explicit `--project DIR`. The default file can be a symlink. Use `--profile FILE` after the command to select a different TOML file; a relative filename is interpreted relative to the project root. If there is no default file and no explicit project root, the current directory is the root for an explicit config. A missing explicit configuration is an error. Relative task paths, source paths, artifacts, providers and transfer history use the project root, independent of the selected file location. Local commands receive engine-owned `DEVTOOL_CONFIG` and `DEVTOOL_PROJECT_ROOT` environment variables. Use the selected file to declare literal business arguments, not a special engine platform mode.

## Local selections

Run `devtool config` to choose a profile and then a compatible device. Use `config --profile` or `config --device` to choose only one. Profile discovery includes project-root TOML files and nested `configs/` files except `configs/device/`, which supplies device choices. Set `DEVTOOL_CONFIG_DIRS` to a colon-separated list of subdirectories to restrict profile discovery. Enter keeps a marked choice, 0 or q cancels both steps. Menus require a terminal.

For automation, pass paths to either or both flags, e.g. `devtool config --profile configs/demo.toml --device configs/device/local.toml`. A single change keeps the other choice. Binding is checked offline before saving a pair. A build-only project can use `config --profile FILE` alone.

Devtool stores relative links in `output/.profile.toml` and `output/.device.toml`. Use `config --show` to display and check paths or `config --clear` to forget both. Changes are serialized under the output lock. A stale writer must retry. An interrupted transaction blocks reads until cleared. Regular files are never removed. Reselect after upgrading from earlier releases. Previous selection files are ignored.

For one invocation use `devtool COMMAND --profile FILE --device FILE`. Each explicit file overrides just its own default. Missing or invalid explicit files fail without fallback. Place task arguments after `--`. Project commands such as build, validate and device-export never read a saved device. Managed operations resolve both inputs before contacting a target. Approved standalone packages with `--image` and `--expected-root`, and explicitly located instances, do not inherit a workspace profile. A single-file project still defaults to `devtool.toml`.

Copy [the reusable configuration template](../templates/devtool.toml) into a new project as `devtool.toml`. The template contains a minimal `commands` object with a harmless doctor command. Add optional TOML tables and fields only as needed; see the [complete example](../examples/complete/devtool.toml). At least one task is required; an empty object does not implicitly select any project action. TOML is the project configuration format. Duplicate keys, date/time values and non-finite numbers are rejected. Run `devtool validate` and `devtool plan` for the intended action before executing it.

A TOML profile may set `include` to one TOML file, which may in turn include its own base. Each path resolves relative to the including file within the project. The reader rejects cycles and applies overlays from the oldest base to the selected profile. Tables merge recursively, arrays and scalar values replace their base values, and new keys are appended in declaration order.

```toml
include = "base.toml"

[tasks.worker.source]
branch = "feature"
path = "source/worker-feature"
```

Validation, planning and remote preparation all use the effective configuration. Remote preparation provides a complete default TOML and preserves project-relative source profiles.


### Reusing command arguments

Define named string arrays in `[command_parts]` and reference them with an inline `{ part = "name" }` in an argument array. A profile can override a whole part, including with an empty list. The loader expands parts once after merging profiles, before binding source paths and rendering parameters. Each string is one argument. Plans and effective configuration snapshots contain the expanded arrays. A parameter with `derive = "engine_version"` supplies the running Devtool version and rejects command-line overrides.

```toml
[command_parts]
flags = ["--verbose"]
[parameters.engine]
derive = "engine_version"
[commands]
package = ["my-packager", { part = "flags" }, "--producer", "{{engine}}"]
```

Every name declared or overridden in the selected file must appear in a command after merging. This includes an empty part, which contributes zero arguments when referenced. Shared files may define extra parts for other profiles. If the selected profile spells `flags` as `flag`, Devtool reports the file and unused name and suggests `flags` when a command references it. This check also applies to a single-file configuration.

## Project prefixes

Keep stable project naming prefixes together in the optional `prefixes` object:

```toml
[prefixes]
workdir = "/usr/local"
image = "my-project"
container = "my-project"
```

- `workdir` is consumed by the explicit `devtool remote prepare` operation when `--workdir` is omitted. It defaults to `/usr/local` and must be an absolute remote directory without parent traversal. The shared root is `<prefix>/devtool-workdir`; an administrator provisions that directory once. Devtool creates private subdirectories for the local account and a stable hash of the local account, client hostname, project root, SSH host and port. An explicit absolute `--workdir` overrides the derived path. Named SSH targets without a workdir (or an empty rendered workdir) use the same derived path. Validation/planning never contact SSH.
- `image`, `container`, and other non-secret lower-case identifiers are literal project data, without engine-defined defaults. Explicit base prefixes are exported as `DEVTOOL_PREFIX_<UPPERCASE_NAME>`. Each non-`workdir` prefix also has a user-scoped form `DEVTOOL_USER_PREFIX_<UPPERCASE_NAME>`, computed as `<prefix>-<local-user-key>`. The origin account is resolved from the local Unix user, not from `$USER`, `LOGNAME` or the SSH login. Normal lower-case names are unchanged; unusual names use a normalized collision-resistant key, and a numeric `uid-N` fallback handles containers without passwd entries. The raw origin name/key are available as `DEVTOOL_LOCAL_USER` and `DEVTOOL_LOCAL_USER_KEY`.
- A prepared remote workspace keeps a private `.devtool-bootstrap/owner.json` receipt, recording the original local username/key and a full workspace ID. The uploaded engine uses that origin when running local commands inside that workspace, with `DEVTOOL_WORKSPACE_ID` available as well. Ordinary local commands receive identity variables when prefixes are configured; prepared workspaces expose them even without prefixes. These are provenance/naming hints, not authentication credentials. The engine-owned `DEVTOOL_PREFIX_*`, `DEVTOOL_USER_PREFIX_*`, `DEVTOOL_LOCAL_USER`, `DEVTOOL_LOCAL_USER_KEY`, and `DEVTOOL_WORKSPACE_ID` variables cannot be overridden in project task environments or inadvertently inherited from another profile.
- Project scripts append their own module/role, instance and version suffixes to the user-scoped prefixes. For example, with local user `alice`, `DEVTOOL_USER_PREFIX_IMAGE=my-project-alice` can form `my-project-alice-web:VERSION`, and `DEVTOOL_USER_PREFIX_CONTAINER=my-project-alice` can form `my-project-alice-web`. The engine never implicitly renames existing images, creates containers, labels an image after import, or changes pinned shared dependencies. Application code owns name validation, version/candidate selection, ownership labels and activation. A user prefix alone is not globally unique: distinguish concurrent workdirs/instances with an application-specific suffix and check workspace ownership.

Selecting a different TOML via `--profile` selects its naming prefixes without changing the local project root. Prefix values are not secrets and are visible in plans. See [remote workspace preparation](advanced.md#persistent-remote-workspace-preparation).

## Automatic deployment preparation

A full task or nested module operation can declare `prepare` before its other transfers and commands. For example:

```toml
[tasks]

[tasks.app]

[tasks.app.deploy]
target = "lab"
commands = [["./scripts/deploy.sh"]]

[tasks.app.deploy.prepare]
distribution = "dist"
files = ["scripts/deploy.sh", "config/app.json"]

[tasks.app.deploy.prepare.dependencies]
tools = ["docker", "rsync"]
images = [{"image" = "registry.example.invalid/base@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "platform" = "linux/arm64"}]
```

- `prepare.target`: named SSH target (defaults to the task's target); required if the deploy script runs locally. Named SSH `workdir` is optional; omission or an empty rendered value uses the configured workdir prefix. Docker targets still require a workdir.
- `prepare.distribution`: optional local path to the matching architecture release directory; same rules as `remote prepare`. The target helper is always `./devtool`; a custom engine path is incompatible with automatic preparation.
- `prepare.files`: explicit project-relative regular files only; no symlinks, `.git` paths, engine state files, directory trees, credentials or automatic source synchronization. The selected TOML is installed as remote `devtool.toml` and, when inside the local project under another name, also at its original relative path. Both paths contain the same resolved snapshot. Preparing a different profile updates the default without changing previously prepared selections. Total management data is limited to 32 MiB; use the existing artifact transfers for larger payloads. Existing managed files may be replaced only if unchanged since the last installation; matching unmanaged files are reused but not claimed. No stale file deletion.
- `prepare.dependencies.tools`: explicit tool names checked on the SSH target; missing tools fail, rather than implicitly installing host OS packages. `prepare.dependencies.images`: explicit tagged or SHA-256-pinned image references with `linux/amd64` or `linux/arm64` platform. Pull only absent dependencies, verify the inspected platform and pinned digest, never refresh or replace an already present mismatched image. Prefer digest-pinned dependencies.

Configured parameters/templates can be used in these fields. `prepare` is an ordinary first transfer step in the task, not a second workflow scheduler. With a local operation script it exposes `DEVTOOL_REMOTE_HOST`, `DEVTOOL_REMOTE_PORT`, `DEVTOOL_REMOTE_WORKDIR`, `DEVTOOL_REMOTE_ENGINE`, `DEVTOOL_WORKSPACE_ID` and origin/prefix variables. A remote command on a prepared target receives the same non-secret naming and workdir metadata. These are reserved engine environment keys, not credentials. Explicitly configured CLI `options` such as `--host`/`--workdir` are consumed by the engine even for single-command `forward_args` recipes; other business flags remain forwarded.

Preparation failures prevent subsequent transfers/commands. It does not imply application deployment rollback; existing recovery/ownership policy remains in the project's recipe. `plan` is read-only and no preparation is added to build, status, or any task which does not declare it or explicitly depend on it. See [automatic deployment preparation](advanced.md#automatic-deployment-preparation).

## Minimal commands

```toml
[commands]
build = "make -j8"
deploy = ["./scripts/deploy.sh"]
status = "docker compose ps"
check = [["make", "check"], ["make", "test"]]
```

Every key is a task name. Quoted keys with dots support modules (`"build.web"`). Values may be:

- A single shell-like command string, parsed using shell quoting rules into words.
- A flat array of strings representing one argument vector.
- An array of argument arrays for multiple commands to execute sequentially.

There is no implicit shell, glob expansion, variable expansion, pipeline or redirection. For shell syntax use a checked-in script or an explicit argument array such as `["sh", "-c", "check && build"]`. The latter is deliberately executable shell code, so keep it in reviewed, trusted project configuration. Use literal argv for parameters that must remain single arguments.

## Module-oriented tasks

Use one object per module inside `tasks` when it has independent source, build, clean and deploy operations. For example:

```toml
[tasks]

[tasks.radio]

[tasks.radio.gnb]
build_commands = [["make", "-C", "source/gnb"]]
clean_commands = [["make", "-C", "source/gnb", "clean"]]
deploy_commands = [["bash", "scripts/deploy-gnb.sh"]]

[tasks.radio.gnb.source]
url = "https://example.invalid/gnb.git"
branch = "main"

[tasks.core]

[tasks.core.service]
build_commands = [["make", "-C", "vendor/core"]]

[tasks.core.service.source]
url = "https://example.invalid/core.git"
branch = "main"
path = "vendor/core"
```

These are illustrative project commands, not a universal radio or core network build recipe. Replace URLs and commands with reviewed project-specific inputs. Devtool expands these declarations into ordinary task names such as `build.gnb` and native source tasks; it does not require a new backend.

Commands run from the project root regardless of the download location. Prefer a short command list for straightforward operations: `"build_commands": [["make"]], "clean_commands": [["make", "clean"]]`. For complex operations, point to an ordinary task-specific script such as `"deploy_commands": [["bash", "scripts/deploy.sh"]]` (relative to the configured working directory). Scripts may use any language, and can own their business validation, branching and transactions; the engine owns module selection, task ordering, execution and accounting. You do not need to expand an entire script into configuration parameters and conditional steps, nor implement a second project-wide scheduler. A read-only engine plan shows the configured script invocation, not its internal commands; use a script's own preview if it provides one.

| Field | Meaning |
| --- | --- |
| `source` | Optional Git/Docker/local source object. Every source belongs to a named task; no top-level source catalog. Default `"type": "git"`: `url`, `path`, `branch`, `revision`, `submodules`, `default`. Git checkout paths are fixed and project-relative; `source/<name>` is the default. Explicit `"type": "docker"`: `url` (tagged image or SHA-256 digest), optional `platform`, `default`. Omit `url` for an existing local component, e.g. `"source": {"path": "frontend"}`. Source paths do not set command working directories. |
| `build_commands`, `clean_commands`, `deploy_commands` | Optional command lists. Use nested argv arrays or a command string/list of command strings, as in ordinary task `commands`. |
| `start_commands`, `stop_commands`, `update_commands`, `test_commands`, `status_commands`, `logs_commands` | Optional additional independent operations. |
| `env` | Common non-secret environment for module operations; inherits `defaults.env`. |
| `default` | Whether the module participates in default `all` operations (default true). An inline `source.default` can also specify the selection. |
| `source_dependencies` | Optional list of other downloadable task names in `tasks`. Download and refresh include their transitive source dependencies once; references to disabled, unknown or cyclic source tasks are rejected. It does not imply build/deploy dependencies. |
| `required_sources` | Optional list of distinct, enabled Git source names required directly by this module. Provides the default `source_dependencies`. An explicit list can add dependencies and must still contain every required name. |
| `build_image_source` | Optional name of an enabled Docker source pinned as `repository@sha256:…`. Use `{{source.image_digest}}` in at least one argument of a `build_commands` or `build.commands` array. The reader substitutes the pinned digest after all overlays and adds the source to the download plan. An explicit `download_dependencies` list must include it. |
| `download_dependencies` | Extra names to include in download and refresh, such as a tool image. The same dependency expansion applies. The two lists must have distinct entries. Consumers of the effective profile can identify source inputs separately. |
| `source.ref` | Name of one enabled Git task listed in `source_dependencies`. Resolves to its canonical checkout path. Declare the URL, branch and path on the owning Git task. A conflicting path or a second source declaration fails validation. |
| `source_test_commands` | Nonempty list of argument arrays. Each command must use `{{source.path}}` for the resolved Git checkout or explicit local directory. The reader expands the marker after all profile overlays, including path overrides, and stores ordinary `test_commands` in the effective configuration. Conflicting test commands fail validation. |
| `status` | `"enabled"` (default) or `"disabled"`. A disabled task is excluded from all native execution and group selection, including explicit selection. Its state/name are checked but its inactive recipe and source layout are not resolved until enabled. `list` and `validate` report disabled names. Use `status_commands` for the service status operation. The aggregate `tasks.all` object is not a disableable module. |
| `forward_args` | Optional boolean (default false). For a single-command operation, pass additional business arguments without requiring `--` or duplicate option declarations. Put the module name before business flags. Engine controls remain reserved; after `--` all arguments are literal. A group with a single such member aliases that member; multi-member groups require an explicit single-command recipe to forward arguments. |

To centralize a public Docker image reference, set a Docker source's entire `url` to `"{{name}}"` and declare a string default with `fixed = true` under `[parameters.name]`. The shared reader resolves it once before binding build arguments or planning downloads. Runtime, derived and nested values are rejected. Keep credentials outside the configuration.

In this example, `devtool download checker` prepares the shared checkout and its tool image. A feature profile only needs to override `tasks.app.source.path` and `branch` to redirect both download and test plans.

```toml
[tasks.app.source]
url = "https://example.invalid/app.git"
branch = "main"

[tasks.checker]
required_sources = ["app"]
build_image_source = "tools"
build_commands = [["make", "build", "TOOLS={{source.image_digest}}"]]
source_test_commands = [["python3", "{{source.path}}/tests/check.py"]]

[tasks.checker.source]
ref = "app"

[tasks.tools.source]
type = "docker"
url = "registry.example.invalid/test-tools@sha256:1111111111111111111111111111111111111111111111111111111111111111"
```

A task group is a nested object containing tasks or further groups. Each leaf is identified by a globally unique name and belongs to every enclosing group; group names are also unique so CLI selection is unambiguous. The explicit `groups` and module-level `cwd` properties are not accepted. Module commands run at the project root. For advanced full-task and per-operation step definitions, an explicit working directory remains available when genuinely needed.

Run `devtool download gnb`, `devtool download gnb --refresh`, `devtool build gnb`, `devtool clean gnb`, or `devtool deploy gnb`. Local-only modules without a downloadable source or source references have no download/refresh operation. `devtool build radio` selects modules in group `radio`; `devtool build all` or simply `devtool build` selects default modules containing a build recipe. Similarly, download/refresh groups are generated by the existing native source engine. All operations run in configuration declaration order unless explicit task dependencies specify another order; shared source tasks are executed once. An independently non-default source referenced by a default module is included in the default source download. A module with `"default": false` is still available by explicit name or group. Unlike this opt-in selection, `"status": "disabled"` removes all native operations; requiring a disabled source is an error. Disable individual task objects, not a dedicated group. A nested `"all": {"build_commands": [...], "deploy_commands": [...]}` object inside `tasks` can override the generated default operations, without dotted task keys. It declares aggregate recipes only, not a source. An explicit full group task such as `build.radio` can override a generated group. Download and source refresh use their own native task groups. `update MODULE` instead executes only the configured `update_commands` service recipe, with no implied fetch, build, deployment, or lifecycle steps.

Keep stages independent: no implicit download, clean, build, test or service activation is added to another operation. `clean` executes exactly the configured commands, never inferred file deletion. `validate`, `plan` and `--check` remain read-only. Native Git clone preserves existing checkouts and download --refresh fetches without changing HEAD. Docker sources execute `docker pull` for both download and download --refresh, without implicit building, exporting or running containers. See [source preparation](sources-artifacts.md#source-preparation) for type-specific fields and policies.

For more advanced operations, use an optional nested operation table with the ordinary [task fields](#full-task-settings):

```toml
[tasks]

[tasks.gnb]

[tasks.gnb.deploy]
dependencies = ["build.gnb"]
target = "lab"
commands = [["docker", "compose", "up", "-d"]]
transfers = [{"kind" = "rsync", "target" = "lab", "source" = "dist/gnb", "destination" = "stage/gnb"}]
```

This replaces a simple deployment recipe; alternatively retain `deploy_commands` in the module table and use the nested table for its other settings. Do not supply both command lists or both commands and step tables. Remote actions default to the named target's workdir, with optional `cwd` override. Artifact/transfer paths remain project-relative per the existing task contract. Ordinary named task objects with `commands`, the `commands` object still work and can coexist with module-oriented task tables. Do not define the same module action twice.

## Project metadata and modules

```toml
schema = 1

[project]
name = "my-project"

[defaults]
module = "all"

[defaults.env]
BUILD_ENV = "release"

[commands]
"build.web" = "pnpm build"
"build.server" = "./mvnw package"

[tasks]

[tasks."build.all"]
dependencies = ["build.web", "build.server"]
```

`devtool build web` resolves `build.web`. If no module is supplied, `devtool build` looks for `build.all` (or the configured default module) and then `build`. `devtool task NAME` selects the exact task or alias; `devtool NAME` is the usual shorthand for arbitrary custom operations. Tool-owned commands `init`, `list`, `validate`, `plan`, `task`, `exec`, `history`, `show` and `artifact` take precedence; use `devtool task NAME` if a configured name overlaps one of them.

## Transfer history

```toml
[transfer_history]
enabled = true
path = ".devtool/transfer-history.jsonl"
max_records = 1000
```

| Field | Type | Default | Meaning |
| --- | --- | --- | --- |
| `enabled` | boolean | `false` | Enable the independent transfer journal. |
| `path` | string | `.devtool/transfer-history.jsonl` | Local file; relative to the configuration directory or an absolute path. |
| `max_records` | positive integer | `1000` | Keep the newest records, evicting the oldest on each write. |

Only execution creates the journal and its parent directory; `validate`, `plan` and `--check` never write it. The enabled plan shows the settings and known transfer metadata. Existing configurations and plans are unchanged when the feature is disabled. Disabling it stops future writes without deleting the existing file. A smaller retention limit takes effect on the next recorded transfer. Pick a path outside any synchronized/staged tree if you do not want the journal to be copied to a target.

### What is recorded

- A direct rsync client command gets `--stats` and `--no-human-readable` with `LC_ALL=C` for exact counts, including direct commands run using `devtool exec` with a project configuration. With normal rsync syntax, source/destination operands and send/receive/local direction are recorded. These are the requested file or directory names, not a list of every changed file; an unfamiliar option syntax may omit path labels. A local copy is marked `direction: "local"`.
- Native `rsync` staging and `oci-delta` image staging report their source directory or image, named target, destination and rsync counters. An already-present OCI candidate verified by the shared helper is marked `measurement: "skipped"` with zero rsync bytes; SSH identity checks are not counted.
- Any configured command can contribute rsync reports through its normal stdout/stderr. To get exact counters, forward the output of `LC_ALL=C rsync --stats --no-human-readable ...` unchanged. The journal uses the task name (for example `deploy.api`) as the module label when it cannot see the script's inner paths. A complete report with exact `sent ... bytes received ... bytes` counts also works without `--stats`. Quiet/suppressed, localized, abbreviated or missing statistics may be unavailable. Multiple reports in one step create separate entries.
- Named SSH commands, direct SSH/scp/sftp and Docker push/pull commands, native Registry transfers and tasks named or aliased as `deploy` or `deploy.*` are also recorded if no rsync report is available. Their byte fields are `null` rather than guessed. Devtool cannot measure arbitrary script subprocesses, Docker registry traffic or SSH connection overhead from their exit codes.

### Label individual transfers inside a script

For a sequential project script, print a single line immediately before each rsync invocation, flush the line, and forward the actual rsync output:

```text
DEVTOOL_TRANSFER {"module":"api","sources":["dist/api/"],"destination":"dev@example.invalid:/staging/api/","direction":"send","target":"dev@example.invalid"}
```

For a direct rsync configured in a step, the optional `transfer_module` identifier overrides the task label for that step. It does not override actual transfer counters.

The marker accepts only optional nonempty string fields `module`, `image`, `destination`, `target`, `direction` (`send`, `receive`, `local`) and a string array `sources`. The label applies to the next observed rsync or verified OCI skip report; a new marker or step completion without a complete report records the pending transfer with unavailable counters. Invalid markers are ignored; they cannot supply counters, exit status, operation ID or executable commands. Emit one marker per transfer attempt and do not interleave concurrent report streams. The outer task and operation identity remain unchanged, so multiple module records for one deployment can be grouped by `operation_id`. Direct and native transfers continue to use their own plan metadata.

### Forward verified OCI skip results

For a script that invokes the shared OCI staging helper, print a label before the invocation (for example, `DEVTOOL_TRANSFER {"module":"api","image":"fixture:1","target":"dev@example.invalid","direction":"send"}`) and forward the helper's original one-line JSON output. Run the architecture-appropriate Devtool executable with the `_internal transport oci-delta` entry point, or the source-mode `python3 -m devtool_core.transport oci-delta` equivalent. Keep the helper's inherited environment and result fields intact. When history is enabled, an already-present image verified by the helper adds a `devtool_transfer_receipt` field to its ordinary JSON result.

The runner supplies an execution-only, private per-step receipt directory to the helper. It consumes a matching receipt once, correlating the verified image and target with descriptive labels (use the helper's SSH host, optionally without the user prefix, for scripted `target` labels). The receipt is not part of the stored plan or journal and is removed with the step. Missing, replayed or mismatched receipts and ordinary JSON claiming `already_present` are not accepted as verified skips; pending labeled attempts retain null counters. A valid skip records zero **rsync** bytes, not zero total network traffic. Mixed rsync, skip and unavailable results remain distinct and ordered by `report_index`. The actual enclosing step exit code/status applies to all records, even if a later module fails after an earlier skip. This is a result correlation contract for trusted project scripts, not a sandbox or attestation against arbitrary code running as the same user.

Each line is a JSON object. The common fields are `schema` (currently 1), `project`, `operation_id` (links to `devtool show`), `requested`, `task`, `step`, `phase`, `target`, `target_kind`, `kind`, UTC `started_at` / `finished_at`, `status` and `exit_code`. For a measured rsync report or verified skip, `measurement` (`"rsync"` or `"skipped"`), `report_index`, `sent_bytes`, `received_bytes`, `total_bytes` and `dry_run` identify the report. `sources`, `destination`, `direction`, `image` and `remote_image` appear when known. Full statistics can also provide `files_transferred`, `transferred_file_bytes`, `literal_bytes` and `matched_bytes`.

**Byte semantics:** sent/received counters are exact rsync protocol bytes from the perspective of the rsync client (a named remote host for a command run there), including rsync metadata and negotiation, after any rsync compression. They exclude SSH/TCP/IP overhead and other commands' traffic, so they are not a cloud provider's precise billed network usage. An unchanged incremental sync can still exchange protocol bytes. File-size and literal/matched-data statistics are separate measures of logical uncompressed content; never add them to protocol bytes. Rsync dry runs may exchange negotiation bytes without copying files; filter `dry_run == true` when analyzing actual file transfers. When exact counters are unavailable, `measurement = "unavailable"` and missing counters/total are JSON `null`. A failed or timed-out operation may still have observed counters, and a completed rsync report does not imply that subsequent deployment activation succeeded.

Interrupted steps additionally include their `interruption` details when available.

The file is written with private permissions using an atomic replacement and a stable sibling `.lock` file so concurrent Devtool writers sharing the path do not lose entries. It retains records in write/completion order. Known secret values are redacted, and command options and environment contents are not copied to this journal. A write error is reported on stderr and in the ordinary operation's step record as `transfer_history_error`; it does not change the command's exit code or trigger a deployment retry. An unexpected existing file is not overwritten.

For example, use jq (an optional analysis tool, not a Devtool dependency) to group measured non-dry-run rsync bytes by module:

```sh
jq -s 'map(select(.measurement == "rsync" and .dry_run == false))
       | group_by(.task)
       | map({task: .[0].task, sent_bytes: (map(.sent_bytes) | add),
              received_bytes: (map(.received_bytes) | add)})' .devtool/transfer-history.jsonl
```

The retention window limits this analysis to records still present.

## Full task settings

Use a named object in `tasks` only when a shorthand command is insufficient. Do not define the same name in both `[tasks]` and `[commands]`.

```toml
[commands]
prepare = "./scripts/prepare.sh"

[tasks]

[tasks.build]
description = "Build the service"
dependencies = ["prepare"]
cwd = "backend"
commands = ["./mvnw verify", ["./mvnw", "package"]]
timeout = 1800
resources = ["project", "builder"]
artifacts = ["backend/target/app.jar"]

[tasks.build.env]
BUILD_MODE = "release"
```

`"forward_args": true` optionally forwards business arguments to a single-command full task just as for module recipes. `commands` on a full task can be a single string or a sequence of command strings/argv arrays. Dependencies are task names (including shorthand commands), run once in order; cycles and missing names are rejected. `cwd` is project-relative, `artifacts` is always relative to the project root, and `timeout` is per command. `resources` defaults to `["project"]`; use an explicit empty array for independent read-only operations. Use `secret_env = { CHILD_KEY = "HOST_KEY" }` to reference an existing host environment value without storing its value. The runner records verified outputs, not necessarily newly produced files. See [advanced reference](advanced.md) for logging, secret handling and optional target/transfer/provider fields.

### Interruption policy

Optional full-task fields are inherited by command steps, generated transfer steps, recovery and cleanup. A `steps` entry can override them independently; module recipes can set them in their per-operation object, such as `tasks.api.deploy` alongside `commands` or `deploy_commands`.

| Field | Values / default | Meaning |
| --- | --- | --- |
| `interrupt_policy` | `"terminate"` (default), `"drain"` | First SIGINT/SIGTERM sends SIGTERM to the owned process group, or waits for the current command to return without signalling it. Both stop subsequent scheduling. |
| `termination_grace_seconds` | positive integer, default `3` | Time allowed after SIGTERM before forcing the process group to stop with SIGKILL. Output continues to be read. |
| `timeout` | positive integer, omitted for no limit | Wall-clock limit per command, including the drain period; on expiration send SIGTERM and allow the configured grace. |

A second distinct interruption forces termination (near-simultaneous duplicate signals from the frozen bootloader are coalesced). Locks are held while the operation is active, including the persisted `DRAINING` and `TERMINATING` states. A drained command's normal return is recorded as a known process result, not as a successful full operation. Exit codes remain 130 for SIGINT, 143 for SIGTERM, and 124 for timeout. The record includes `interruption.reason`, `policy`, `termination_grace_seconds`, `signal` when present, `forced`, `process_exit_code` and `outcome` (`known` or `unknown`). Terminated/timed-out processes may have unknown side effects, even if their signal handler exits successfully. For recognized external targets an unknown result is `INTERRUPTED_UNKNOWN`; ordinary local cancellations/timeouts remain `CANCELLED`/`TIMED_OUT` with the outcome detail. A normal SSH connection loss (exit 255) also remains unknown.

No subsequent task, automatic recovery, cleanup or retry is scheduled after interruptions; the current script owns its transaction and any necessary cleanup. Devtool cannot prove that a remote or separately detached process stopped. Reconcile unknown outcomes before manually retrying. The same fields are available to `devtool exec` via `--interrupt-policy` and `--termination-grace-seconds`.


## Parameters and argument forwarding

For existing scripts, prefer forwarding options without changing the config:

```toml
[commands]
build = "./scripts/build.sh"
```

```sh
devtool build -- --platform arm64 --jobs 8
```

Arguments following `--` are appended verbatim only to the selected task's sole command. A multi-command task or dependency-only group cannot receive forwarded arguments. No arguments are added to dependency tasks. `devtool plan build -- --platform arm64` shows exactly what will execute. Do not send secrets as argv.

For reusable defaults and validated choices, declare non-secret typed parameters:

```toml
[parameters]

[parameters.mode]
type = "string"
default = "release"
choices = ["release", "debug"]

[parameters.jobs]
type = "integer"
default = 4

[commands]
build = ["make", "MODE={{mode}}", "-j{{jobs}}"]
```

Use `devtool build --set mode=debug --set jobs=8`. Supported types are `string`, `integer`, `boolean` (default type is string). A referenced parameter without a default is required. Each placeholder is substituted within an individual argument without a second round of parsing. Unknown and unused overrides fail, so misspelled flags do not silently change behavior. Parameters may also be used in declared task paths, non-secret environment fields and optional target/transfer settings.

Write `{{{{` and `}}}}` to produce literal double braces in configured strings. For example, Docker's Go template can be passed as `["docker", "inspect", "--format", "{{{{.State.Status}}}}", "{{container}}"]`. After planning, Docker receives `{{.State.Status}}` and the resolved container name as separate arguments. Values supplied by parameters or forwarded after `--` remain literal data; they are not parsed as Devtool placeholders.

### Fixed parameters

Use a boolean `fixed` flag to protect a configured default from command-line overrides.

```toml
[parameters.format]
default = "text"
fixed = true

[commands]
report = ["generate-report", "--format", "{{format}}"]
```

`devtool plan report` renders `--format text`. Assigning `format` via `--set` or a project option fails even if the supplied value matches the default. Arguments after `--` go directly to the program and remain outside parameter resolution.

The check applies to the merged profile. A child profile can choose its own default in TOML. `fixed = true` requires a default and works with string, integer and boolean parameters. Omit the flag or set it to `false` for ordinary overrides. The derived `engine_version` is always read-only.

## Aliases and checks

```toml
[commands]
"service.inspect" = ["docker", "ps"]

[aliases]
inspect = "service.inspect"
```

Aliases map to existing task names. In this example, `inspect` is an optional configured command. Use `devtool validate` to validate the schema and dependency graph, `devtool list` to discover tasks, and `devtool plan COMMAND` before operations whose effects should be reviewed. `--check` reports local preflight status without execution, and `--json` emits a structured operation result for automation. All commands return a nonzero exit status on failure.

## Optional source and artifact declarations

Each downloadable task object generates grouped download/refresh operations. Full tasks may declare `tools`, `requires`, `images`, `manifest` and `verify_manifests` for local input and immutable build-output checks. See [source groups and artifact contracts](sources-artifacts.md).

## Advanced workflows

Projects can define native CLI option names via `[options]`, computed defaults via `derive`, conditional tasks/steps via `when`, independent step tables and explicit failure/cleanup commands. See [workflow reference](workflows.md).

### Output location

`DEVTOOL_OUTPUT_ROOT` defaults to `output` relative to the project. It may name a dedicated absolute directory. Explicit `--profile` never modifies selection. Default transfer history is `output/state/transfer-history.jsonl` (an explicit `path` remains unchanged).

## Managed device inputs

A project can declare a device profile and an absolute deployment root as in
[the offline example](../examples/device-project.toml). Each service is a task
named `deploy.NAME` with an `image_key` for firmware delivery, one argv array and optional
`check`, `dependencies` and `container` fields. Only service dependencies
are allowed. A one-shot helper declares `oneshot=true` and an existing
`image_key`. The engine never executes these tasks on the local machine.
The project owns service names, topology and authorization labels.

Use an owned, regular TOML file up to 128 KiB. Normal Git checkout modes
such as 0644 and 0664 work without a permission change. Symlinks, multiple
hard links and world-writable files are rejected. Anyone with read access
can see inline secrets. Limit access to the repository and its copies.

Define the device with `[device]` (host in user@host form,
optional port and password) and `[profiles.KEY]`. Each public path names
one scalar relative to either table. Paths cannot shadow each other.

An optional `device.host_key` accepts one previously verified OpenSSH
`ssh-ed25519 BASE64` public host key without a comment. The controller
checks that key for the selected host and port in a temporary known-hosts
file for both password and key authentication. It does not enroll the host
in a user's SSH files. Verify the new key independently before rotating it.
Without this field, OpenSSH uses its regular host trust configuration.

The example expects an account table plus an edge profile with a cores
array. `files` maps private paths under secrets/ to JSON inputs.
A direct path serializes one value. Use `{from="accounts", select="choice"}`
to serialize just the record indexed by the selected profile's `choice`.
A missing selection fails binding. Public references cannot access that collection.
No private file content or authentication is returned by a plan.

For device-only projects without firmware members, additional inspection tasks are available.

- `devtool device-check --device FILE` checks file access and structure, plus binding when a profile is selected.
- `devtool device-check --profile PROJECT --device FILE` also checks binding.
- `devtool plan deploy --profile PROJECT --device FILE` renders public arguments offline.
- `devtool device-export --profile PROJECT` emits only the unbound deployment declaration.
  Optional `--output PATH` creates a new file and refuses to overwrite one.

Set `DEVTOOL_CONFIG_DIRS` to a colon-separated list of simple subdirectory
names under configs to restrict interactive project discovery. Explicit
project selections still go through normal validation.

A public CIDR field may supply an address by offset, for example
`{{device.nets[0]@2}}` selects the address two positions from the network
base. Out-of-range offsets and IPv4 broadcast addresses are rejected.
See [managed delivery](managed.md) for the verifier and transaction CLI.

## Firmware service mapping

Declare `firmware.topology` once. It selects the device profile and expands
`{{firmware.topology}}` in service commands and checks. A standalone device
project without firmware sets `device.profile` directly. Each regular
`deploy.NAME` declares its `image_key`. Multiple services may share a key.
One-shot tasks use an existing regular image key. The loader derives managed
targets and the sealed service mapping. See [device project](../examples/device-project.toml).

## Component projects

See [component.toml](../examples/component.toml) for a complete plan.
A project with `firmware.members` declares `platform`, `architecture`,
`topology`, `runtime_contract` and a member table. Every image
slot has exactly one source. Use `{ task = "group.leaf" }` to compile
a member, or `{ source = "group.base" }` for a pinned Docker download.
One-shot jobs reference existing slots through their deployment task.
The engine assembles the build graph without decoding command-line options.

Each built member binds a Git checkout, Git dependencies and a pinned
`build_image_source`. Its build table takes an immutable `builder_image`,
a persistent `build_dir` below `build/`, an immutable `output_dir` below
`target/{{build_id}}/` and one explicit command array. Declare a string
`build_id` parameter, normally with `derive = "utc_tag"`. Paths are relative
to the output root. Use `{{config_key}}` in directory declarations for the
selected project path without its extension or leading configs directory.
Separate incompatible targets and modes by directory. Keep batch IDs out
of persistent paths. Each task MUST run its own incremental build logic.

The compiler receives `BUILD_DIR=/work/build`, `OUTPUT_DIR=/work/export/result`
and `DEPS_DIR=/inputs/deps` as environment variables. When the project declares
`jobs` and `build_profile`, the engine exports `BUILD_JOBS` and `ARTIFACT_PROFILE`.
The current directory is /inputs/component. All source snapshots are read-only.
Dependencies use their leaf names. The compiler receives SOURCE_REVISION
and BUILDER_IMAGE_ID, writes intermediates under the build mount and
creates result in the empty export mount. Unsafe links and hardlinked
output files are refused. A surviving writer marker under state/component-locks
requires checking the exact recorded Docker container before retrying.

Declare `image.inputs` as a nonempty list of disjoint files and directories
relative to the primary checkout. Include the recipe, packaging script and
runtime files. The controller hashes the frozen inputs and rejects links,
ELF payloads and changed files. The image command receives `TARGET_DIR`,
`BASE_IMAGE`, `IMAGE_REF`, `ARTIFACT_PROFILE`, `SOURCE_REVISION` and
`BUILDER_IMAGE_ID`. Build the supplied local tag. Each target may set
`test_only = true` on its build table. Restrictions propagate to packages
and retained members. Reassembly checks the current image inputs and pinned
base even for sealed members. Independent verification requires no source.

Component projects use a dedicated workflow. Set `DEVTOOL_WORKFLOW=firmware` in a launcher to enable the same help and command limits before a profile is selected. Normal task projects keep the generic command set.

- Run `config`, `download`, `build` and `deploy` for the first installation. Repeat `build` and `update` for changes. See [managed operations](managed.md).
- `build --dry-run --json` exposes resolved inputs and unbound declarations in `component_plan`. The build reads no device file. `download --refresh` refreshes the selected sources.
- `build KEY` accepts a built image key. If other images exist the latest matching sealed complete parent supplies their identities. Run `update KEY` with that child. The parent stays protected while referenced. A single-image project produces a complete package.
- `build [KEY] --image-only` checks the latest target batch per selected key, its receipt and contents, the compiler and the compilation inputs. In the image table list packaging-only paths in `runtime_only`, a subset of `inputs`. Leave shared files out of this subset. Undeclared changes require compilation.
- `build --image-only --target KEY=DIR` uses explicit component results. Use
  `--reuse KEY=DIR --reuse-root KEY=SHA` for sealed releases and
  `--retain-from DIR --retain-root SHA` to bind omitted slots in a partial update.
- `source-lock -- export --image DIR --expected-root SHA --output FILE`
  records source identities. Use `verify` or `restore` with `--lock FILE --expected-lock SHA`.
  Restore uses `--from-project DIR` and requires a clean local donor and a new source tree.
- `protect-firmware -- --build-id ID --reference NAME` protects a batch.
  Preview retirement with `clean --local --build-id ID --kind target --local-only`.
  Application requires the matching preview digest. Retirement never clears persistent build trees.
- Keep the installed controller and root approval independent of sealed content.
