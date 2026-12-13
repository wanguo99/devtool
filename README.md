# Devtool

**One command execution engine, explicitly selected project configurations.**

Devtool simplifies development and operations by running project-defined commands. It does not prescribe a programming language, build system, deployment strategy, container runtime, or directory layout. Use your existing scripts and tools; let Devtool handle task ordering, execution, exit codes, plans and operation records.

## 1. Build or download the executable

Use the architecture-appropriate Linux executable. Build it with `./scripts/build-binary.sh` (Docker), or `./devtool build binary` in this source checkout. For offline packaging, set `DEVTOOL_BINARY_BUILDER` to a trusted local SHA-256 image ID. The output is `dist/linux-$(uname -m)/devtool`; see [binary distribution](docs/binary.md). Copy this single file into any project. The executable contains its Python runtime; configured external commands still require their project tools.

For source development the repository launcher requires Python 3.11+; no runtime third-party Python dependencies are needed. The executable discovers a local `output/.devtool.toml` selection or legacy `.devtool.toml` / `devtool.toml` in the current directory or an ancestor (hidden selection takes precedence). `--project DIR` selects the project root, and `-c FILE` / `--config FILE` selects a TOML file relative to that root (or an absolute file). Project configuration uses TOML.

## 2. Integrate Devtool into a project

For a new project, place the matching executable and the [configuration template](templates/devtool.toml) at its root:

```sh
DEVTOOL_REPO=/path/to/devtool
cd /path/to/my-project
cp -n "$DEVTOOL_REPO/dist/linux-$(uname -m)/devtool" ./devtool
cp -n "$DEVTOOL_REPO/templates/devtool.toml" ./devtool.toml
```

The template is a valid minimal TOML document with one harmless `doctor` command. Add only the objects and fields you need. Optional settings and illustrative values are documented in the [configuration reference](docs/configuration.md) and [complete example](examples/complete/devtool.toml); The template contains no real target or credential. The copy commands do not overwrite existing files; for an existing project, review its current launcher and configuration before replacing them.

The copied file contains:

```toml
[commands]
doctor = ["uname", "-m"]
```

Then check the result without running a build or deployment:

```sh
./devtool validate
./devtool list
./devtool plan doctor
```

`validate` checks the configuration and dependency graph; for configured build or deploy tasks, `--check` also checks local prerequisites. The minimal template validates immediately. An empty object has no configured tasks and does not validate. The sample script commands require the corresponding project scripts to exist. Alternatively, run `./devtool init` in a project without an existing config to generate a small active starter configuration.

### Local output layout

By default local selection, state and temporary work live under `output/`.
`DEVTOOL_OUTPUT_ROOT=/absolute/dedicated/path` (or a project-relative directory)
selects an independent output root; use separate roots for different users and
checkouts. For discovery with a custom root specify `--project DIR`. Devtool
validates the owner and workspace marker, never follows output symlinks, and
never overwrites a regular configuration file. `config --migrate` explicitly
copies a valid old TOML selection while preserving the old link. A legacy JSON
link requires explicit selection of an existing TOML. Planning is read-only.
Commands receive `DEVTOOL_OUTPUT_ROOT`, `DEVTOOL_BUILD_ROOT`,
`DEVTOOL_TARGET_ROOT`, `DEVTOOL_IMAGE_ROOT`, `DEVTOOL_STATE_ROOT`; local
scratch `TMPDIR` is under `output/build/cache/tmp`. Engine records are stored
in `output/state/devtool/<uid>/<project-key>`, logs under `output/build/logs`.
Explicit `DEVTOOL_STATE_HOME` remains a legacy override. Clearing build/cache
and logs does not erase operation records or selected configuration. Projects
that previously used a file named `output` must select a different output root.

### Multiple configurations in one source project

One source checkout can support several product features or target variants. Keep each configuration in its own TOML file; the project directory and command working directories stay the same. For example:

```text
project/
  devtool
  output/.devtool.toml -> ../configs/config-a.toml   # local selection, ignored by Git
  configs/config-a.toml
  configs/config-b.toml
  scripts/
  source/
```

```sh
./devtool build                         # default file or symlink
./devtool -c configs/config-b.toml download
./devtool -c configs/config-b.toml build
./devtool config configs/config-b.toml  # validate and switch the default
./devtool config                         # choose a configuration by number in a terminal
./devtool config --show                  # print the selected file
```

Without a filename, a terminal displays numbered, validated TOML configurations from the project root and nested `configs/` directories, marks the current choice, and accepts 0 or an empty entry to cancel. Non-interactive calls print the current selection; `--menu` explicitly enables selection from redirected input. New default selections use `.devtool.toml` (ignore it in Git); existing legacy defaults remain compatible. `config FILE` validates the file without executing its tasks, then atomically switches the default symlink. It does not overwrite a different regular `devtool.toml`; move that file to a named configuration first if adopting profiles. `-c FILE` only affects the current invocation and does not change the default. Each configuration specifies its own commands, including ordinary script arguments such as a target platform. The engine does not interpret project features. The symlink's location or explicit `--project DIR` determines the project root, not the configuration's physical parent directory. Source paths, default command directories, providers and transfer-history paths remain relative to the project root. Local commands receive `DEVTOOL_CONFIG` (selected absolute JSON path) and `DEVTOOL_PROJECT_ROOT`; plans and operation records identify the selected file. Use the same project name for configurations sharing mutable resources and the same checkout. If different source branches must coexist, configure different source paths rather than automatically switching an existing checkout.

Profiles can [reuse command arguments](docs/configuration.md#reusing-command-arguments) with `[command_parts]`. Devtool flags unused names in the selected file before it runs a command. A shared base can define parts for different variants.

### Project-owned lifecycle and cleanup

Build, deploy and service operations are independent tasks. Treat build identities as internal project state where the project supports automatic candidate selection; an instance selector such as `--tag` is a project option, not an engine-wide version or instance convention. Configure applicable cleanup tasks (for example `clean.containers`, `clean.images`, `clean.artifacts`, `clean.cache`, `purge`) as ordinary TOML commands. They should preview by default, verify ownership and current/rollback references, and require explicit confirmation for destructive data removal. Devtool forwards arguments to the project; it does not implement global Docker cleanup, infer resources from names, or translate omitted tags into a server-wide action.

Compose projects can share the engine's implementation of stopped-container and network removal, cleanup journaling, and restoration of a saved Compose revision. Project recipes supply the resource names and readiness checks.

See [lifecycle integration and update checklist](docs/integration.md#lifecycle-and-distribution-checklist) and the [complete example](examples/complete/devtool.toml). Existing projects must retain their own deployment safeguards.

### Prepare a persistent remote workspace

On the remote Linux machine, an administrator can provision a shared sticky directory once (do not run this on an unintended host):

```sh
sudo install -d -o root -g root -m 1777 /usr/local/devtool-workdir
```

From the local project, explicitly prepare a remote workdir and upload the matching Devtool executable:

```sh
./devtool remote prepare --host user@example.invalid --dry-run
./devtool remote prepare --host user@example.invalid --distribution /path/to/release
./devtool remote prepare --host user@example.invalid --workdir /srv/my-project --distribution /path/to/release
```

Without `--workdir`, the result uses `<prefix>/devtool-workdir/<local-user>/workdir-<stable-id>`, with `/usr/local` as the default prefix. Configure the prefixes together in the selected TOML:

```toml
[prefixes]
workdir = "/usr/local"
image = "my-project"
container = "my-project"
```

Changing `workdir` to `/srv` requires provisioning `/srv/devtool-workdir`. The explicitly configured `image` and `container` prefixes are passed as `DEVTOOL_PREFIX_IMAGE` and `DEVTOOL_PREFIX_CONTAINER` to local project scripts. Their derived forms, `DEVTOOL_USER_PREFIX_IMAGE` and `DEVTOOL_USER_PREFIX_CONTAINER`, append the originating local username (or a safe normalized key): e.g. `my-project-alice`. Projects append role/instance and version suffixes, and may apply the returned ownership labels. A private remote `owner.json` receipt preserves this origin across later operations even when the SSH login is a shared account; it is an attribution hint, not a security boundary. Devtool does not decide how applications name their images or runtime resources. The same local account, client host, project and SSH target/port reuse the same directory. Preparation returns JSON containing the resolved workdir and engine path; `--dry-run` resolves them without contacting the host. The command installs only Devtool (no project files, images or service activation). The engine validates the target architecture, local release checksum and transferred bytes, reuses matching executables and refuses to replace unrelated or locally modified files. See [remote workspace preparation](docs/advanced.md#persistent-remote-workspace-preparation).

### Configure automatic deployment preparation

Declare the SSH target, explicit management files and remote prerequisites in a deployment recipe. A configured `prepare` runs automatically before that task's artifact transfers and commands:

```toml
[prefixes]
workdir = "/usr/local"
image = "demo"
container = "demo"

[parameters]

[parameters.host]
type = "string"

[parameters.workdir]
default = ""

[options]
host = "host"
workdir = "workdir"

[targets]

[targets.lab]
kind = "ssh"
host = "{{host}}"
workdir = "{{workdir}}"

[tasks]

[tasks.all]
build_commands = [["make", "-C", "source/app"]]

[tasks.all.deploy]
target = "lab"
commands = [["./scripts/deploy.sh"]]

[tasks.all.deploy.prepare]
files = ["scripts/deploy.sh"]

[tasks.all.deploy.prepare.dependencies]
tools = ["sh", "docker"]
images = []
```

`devtool plan deploy --host user@example.invalid` resolves the target without SSH; `devtool deploy --host user@example.invalid` creates the workdir, installs the matching engine, synchronizes the selected TOML and listed files, checks tools, pulls only missing declared images and executes the deployment recipe. The shared root must be provisioned as above if workdir is omitted. An explicit `--workdir` overrides the derived path. Declare artifact transfers separately (`rsync`, `oci-delta`, `registry`); preparation does not implicitly send build payloads, start containers or download project sources. See [deployment preparation](docs/advanced.md#automatic-deployment-preparation).

`build` runs the configured local commands against the files currently in the project, including uncommitted edits when the build recipe uses those files. The engine never implicitly clones/fetches Git sources, checks out a version, requires a clean tree or selects a remote revision. `download` and `download --refresh` are explicit, independent source-management actions; an application's own scripts may deliberately enforce additional source policies.

## 3. Configure the project's existing commands

If writing **`devtool.toml`** from scratch, a typical web or service project could use:

```toml
[commands]
build = "pnpm build"
test = "pnpm test"
deploy = "./scripts/deploy.sh"
update = "./scripts/update-service.sh"
start = "docker compose up -d"
stop = "docker compose stop"
status = "docker compose ps"
logs = "docker compose logs --tail 100"
backup = "./scripts/backup.sh"
```

These are example commands; replace them with the commands your project already uses. No `[project]` table, plugin, backend, or additional file is required. `devtool init` can generate a starter config without overwriting an existing file.

### Describe each module in one TOML table

For a project with several independently downloadable, buildable and deployable modules, keep their source and action recipes together in the same `devtool.toml`. Every downloadable source, including a dependency or an image with no build command, is a named object in `tasks`. There is no separate top-level source catalog. No per-module file, Python backend or plugin is needed:

```toml
[tasks]

[tasks.apps]

[tasks.apps.frontend]
build_commands = [["pnpm", "--dir", "source/frontend", "build"]]
clean_commands = [["pnpm", "--dir", "source/frontend", "clean"]]
deploy_commands = [["rsync", "-az", "source/frontend/dist/", "dev@example.invalid:/srv/web/"]]

[tasks.apps.frontend.source]
url = "https://example.invalid/frontend.git"
branch = "main"

[tasks.apps.backend]
build_commands = [["make", "-C", "vendor/backend"]]
clean_commands = [["make", "-C", "vendor/backend", "clean"]]
deploy_commands = [["bash", "scripts/deploy-backend.sh"]]

[tasks.apps.backend.source]
url = "https://example.invalid/backend.git"
branch = "main"
path = "vendor/backend"
```

The commands above are illustrative recipes; substitute the project's actual Git URLs and build/deploy tools. The nesting under `tasks.apps` defines group membership; no `groups` field is needed. Git downloads go to `source/<task-name>` by default, or exactly to the project-relative directory specified by `source.path`. Group nesting never changes that path. All module recipes run in the project root; pass an explicit directory argument to the command when needed.

**Keep recipes as simple as the operation allows.** A plain `make` or `make clean` belongs directly in TOML; for a component in another directory use `make -C path/to/component`. If deployment needs substantial platform-specific logic, use an ordinary project script (shell, Python, compiled executable, or another language) for that operation, rather than recreating its logic as TOML parameters or conditional steps:

```toml
[tasks]

[tasks.service]
build_commands = [["make", "-C", "service"]]
clean_commands = [["make", "-C", "service", "clean"]]
deploy_commands = [["bash", "scripts/deploy.sh"]]
forward_args = true

[tasks.service.source]
path = "service"
```

Here `scripts/deploy.sh` is relative to the project root. Devtool selects the module and action, runs the configured command and records its outcome. The script implements only that deployment, including any project-specific arguments, validation and rollback. It does not need to implement a second task dispatcher. No module-level `cwd` is needed. `devtool plan deploy service` shows the script invocation; it does not inspect or run the script.

Source downloaders are selected by `source.type`: omitted or `"git"` uses Git; `"docker"` pulls an explicitly tagged or digest-pinned image into the local Docker engine. Docker sources do not create a checkout directory, and their commands default to the project root.

```toml
[tasks]

[tasks.build-image]

[tasks.build-image.source]
type = "docker"
url = "registry.example.invalid/team/builder:1"
platform = "linux/amd64"
default = false
```

`./devtool download build-image` runs `docker pull --platform linux/amd64 registry.example.invalid/team/builder:1`. Each Git source uses one canonical, non-symlink checkout path. For a project-specific submodule mirror or other special preparation, define a separate named module with its own `build_commands`. Use `"forward_args": true` for a single-command recipe that parses its own business options.

```sh
./devtool download frontend     # native source download (Git by default)
./devtool download frontend --refresh  # fetch without merging or resetting
./devtool build frontend        # only the configured frontend build commands
./devtool clean frontend        # run only the explicit clean commands
./devtool plan deploy apps      # read-only plan for the group
./devtool build all             # all default modules, in configuration order
```

Download-only dependencies are also ordinary task objects. Reference their task names in `source_dependencies`; use `"status": "disabled"` to turn off obsolete or temporarily unused tasks, or `"default": false` to keep a valid task available for explicit selection without including it in the default operation.

```toml
[tasks]

[tasks.app]
source_dependencies = ["library"]
build_commands = [["make", "-C", "source/app"]]

[tasks.app.source]
url = "https://example.invalid/app.git"

[tasks.library]

[tasks.library.source]
url = "https://example.invalid/library.git"

[tasks.old-app]
status = "disabled"

[tasks.old-app.source]
url = "https://example.invalid/old.git"
```

Disabled tasks do not generate executable operations or source downloads; they appear in `list` and `validate`. Declaring an enabled task's source dependency as disabled is an error.

Use `required_sources` when an inherited module needs a minimum set of Git dependencies. The reader uses that list as the default `source_dependencies` and checks explicit replacements. Set `build_image_source` to an enabled, digest-pinned Docker source and pass `{{source.image_digest}}` in a build argument. This keeps the tool's input and its download in sync. A Docker source URL may reference a fixed string parameter, for example `url = "{{tools_image}}"`.

Use `download_dependencies` for extra downloads such as a tool image that the component does not consume as source code. A module can select one of its Git dependencies with `source.ref` to share its existing checkout. To keep tests aligned with a feature profile, use `source_test_commands = [["python3", "{{source.path}}/tests/check.py"]]`. The profile reader fills in the checkout path after applying all overrides. See [module-oriented tasks](docs/configuration.md#module-oriented-tasks).

The dedicated engineering commands are config, download, build, deploy, start, stop and update. `update` executes a configured service-update recipe (`update_commands`); it never implicitly fetches sources or restarts anything. Use `download --refresh` for source refresh. Additional operations (clean, status, tests, logs, maintenance) are configured tasks, available by name or through `task NAME`. Planning, validation and history remain generic inspection utilities.

Download, build, clean and deployment are separate phases, not implicit dependencies. Tasks can share source entries and use the existing dependency, target, artifact and transfer controls. See [module-oriented tasks](docs/configuration.md#module-oriented-tasks) for the complete fields and [example](examples/modules/devtool.toml).

Projects do not need a project-wide action parser, task planner, or executor.

## 4. Run the commands

```sh
./devtool build
./devtool test
./devtool deploy
./devtool status
./devtool logs
./devtool backup
```

Any configured name is a command, not just `build`, `test` or `deploy`. Devtool does not automatically build before deployment or start containers after building. Only the configuration decides what happens.

```sh
./devtool list                  # discover configured commands
./devtool plan deploy           # read-only plan, no execution
./devtool build --check         # check local executable and input availability
./devtool build --json          # machine-readable result; output on stderr
./devtool history               # inspect previous operations
```

A single command can receive additional arguments after `--`, without declaring every option in Devtool:

```sh
./devtool build -- --mode production
./devtool deploy -- --host user@example.invalid
```

Additional arguments go only to the requested single-command task, not to its dependency tasks. Complex argument workflows can instead use declared parameters. Commands are run from the project root by default.

Set `fixed = true` alongside a parameter's `default` to keep its value under project control. Devtool rejects assignments to that parameter via `--set` or a configured option before running any task. See the [configuration reference](docs/configuration.md#fixed-parameters).

### Keep a bounded transfer history

Enable an optional journal in the project configuration to analyze deployment and file-transfer activity:

```toml
[transfer_history]
enabled = true
path = ".devtool/transfer-history.jsonl"
max_records = 1000
```

| Setting | Default | Purpose |
| --- | --- | --- |
| `enabled` | `false` | Enable transfer records without changing ordinary operation history. |
| `path` | `.devtool/transfer-history.jsonl` | Local journal path, absolute or relative to the project configuration directory. |
| `max_records` | `1000` | Positive record limit; retain only the newest entries on each write. |

Devtool records the task/module, source or image, destination, target, timestamps, outcome and actual rsync sent/received bytes when available. The journal uses JSON Lines (one JSON object per line), with private permissions and concurrent-writer-safe retention. Disabling it preserves previous entries. `validate`, `plan` and `--check` never write the file.

Direct rsync commands (including `devtool exec -- rsync ...`) and native rsync/OCI transfers are measured automatically. Project scripts can forward their own exact statistics by running `LC_ALL=C rsync --stats --no-human-readable ...` and passing its output through to Devtool. A script performing several module transfers can emit a `DEVTOOL_TRANSFER` JSON label before each rsync invocation to associate its module, endpoints and direction with the observed counters. If a project script delegates OCI staging to the shared Devtool helper, forward its unchanged one-line JSON result after the module label. A verified already-present image produces a separate `measurement: "skipped"` record with zero rsync bytes; unsupported or unverified reports remain unknown. SSH or deployment operations without observable counters are recorded with unknown byte counts, not inferred from artifact sizes.

The `sent_bytes`, `received_bytes` and `total_bytes` fields measure rsync protocol traffic, including negotiation and metadata, but not SSH/TCP/IP overhead. A no-change incremental sync still exchanges some bytes; dry runs are marked separately. Inspect recent entries with:

```sh
tail -n 10 .devtool/transfer-history.jsonl
```

See [transfer history](docs/configuration.md#transfer-history) for the complete record schema, retention behavior and examples for aggregating usage by module.

### Safe interruption of long operations

Simple commands still terminate their owned process group on interruption. A long-running task can explicitly opt in to draining its current command rather than immediately signalling it. For example, a module deployment can set:

```toml
[tasks]

[tasks.api]

[tasks.api.deploy]
commands = [["./scripts/deploy-api.sh"]]
interrupt_policy = "drain"
termination_grace_seconds = 30
timeout = 1800
```

The first Ctrl-C or SIGTERM stops scheduling subsequent commands, but lets the current command finish while retaining the resource locks and streaming its output. A second interruption forces termination; the configured timeout continues to apply. The default `terminate` policy sends SIGTERM and allows three seconds (or the configured grace) before SIGKILL. The operation record distinguishes the cancellation/timeout from the observed process result and potentially unknown external outcomes. No automatic retry or rollback follows an interruption. See [interruption policy](docs/configuration.md#interruption-policy).

## 5. Combine commands into workflows when needed

A command may use a shell-like string, an explicit argument array, or multiple argument arrays. Strings are split into words, **not** evaluated by a shell. For pipelines or redirections, use a project script or explicitly specify `['sh', '-c', '...']` as an argument array.

```toml
[commands]
test = [["pnpm", "check"], ["pnpm", "test"]]
build = ["pnpm", "build"]
deploy = "./scripts/deploy.sh"

[tasks]

[tasks.release]
dependencies = ["test", "build", "deploy"]
```

```sh
./devtool release
./devtool plan release
```

Tasks execute once in dependency order and stop on the first failure. With more complex projects, add named modules, parameters, working directories or outputs only where required:

```toml
[commands]
"build.frontend" = "pnpm build"
"build.backend" = "./mvnw package"

[tasks]

[tasks."build.all"]
dependencies = ["build.frontend", "build.backend"]
```

Then use `devtool build frontend`, `devtool build backend`, or `devtool build`. See [configuration reference](docs/configuration.md) for the complete syntax and [integration guide](docs/integration.md) for migrating an existing project.

## 6. Core and optional extensions

| Core engine | Optional capabilities |
| --- | --- |
| Configuration, command arguments and task dependencies | Named SSH or Docker execution targets |
| Read-only execution plans and preflight checks | Registry, rsync, OCI and archive transfers |
| Process execution, output, timeout and exit codes | Python providers for dynamic task definitions |
| Logs, operation history, resource locks and artifact identities | Bounded transfer history, declarative Git source groups, verified candidate manifests and ELF strip preparation |

The core runs independently of the optional targets and transfers. Ordinary project configurations simply call their existing build/deploy scripts, including scripts that already use Docker or SSH. The tool does not own database migrations, release compatibility, application rollback or production policy. [Advanced features](docs/advanced.md) are available for projects that actually need them.

## Source structure

The implementation is divided by responsibility rather than by application:

| Directory in `src/devtool_core/` | Responsibility |
| --- | --- |
| `cli/` | Argument parsing, command dispatch, helper entry points |
| `config/` | Project discovery, TOML decoding, validation and providers |
| `planning/` | Dependency graph, parameters and read-only execution plans |
| `execution/` | Process execution, preflight, logs, locks and operation state |
| `runtime/` | System-command, SSH, Docker and packaged-runtime adapters |
| `artifacts/` | File/tree identities, manifests, archives, pinned downloads, ELF strip |
| `delivery/` | rsync, Registry, OCI and offline image delivery |
| `sources/` | Git source catalog and checkout operations |

`model.py` contains shared data contracts. Tests are separated into `tests/unit/` and opt-in `tests/integration/`; `templates/` contains the reusable configuration, while `examples/` contains generic, synthetic configurations. Application configurations belong in their own repositories. See [architecture and dependency boundaries](docs/architecture.md).

## Development

This repository also uses Devtool for its own checks:

```sh
./devtool test
./devtool --project examples/simple plan release
./devtool --project examples/simple release
./devtool --project examples/simple backup -- --dry-run
```

Run an explicitly supplied local command, even without a project config, with `devtool exec -- COMMAND [ARG...]`. CI and external schedulers can call any configured task and use its exit code or JSON result.

The fast suite checks the minimal TOML template, the complete example and optional extensions with valid, read-only plans.

For changes affecting image delivery or the executable, run the corresponding opt-in checks:

```sh
./devtool test docker
./devtool build binary
./devtool test binary
./devtool build wheel
```

Use the [existing-project compatibility matrix](docs/validation.md) to check changes against Smart Alarm, ZipPOS and NTN workspace without replacing their launchers or contacting a deployment host.

- [Reusable configuration template](templates/devtool.toml)
- [Executable distribution and builds](docs/binary.md)
- [Source architecture and module boundaries](docs/architecture.md)
- [Migration coverage and ownership](docs/migration-coverage.md)
- [Real-project and ARM64 deployment validation](docs/validation.md)
- [Configuration reference](docs/configuration.md)
- [Conditional workflows, custom flags and recovery](docs/workflows.md)
- [Source groups, artifact manifests and strip](docs/sources-artifacts.md)
- [Advanced execution and delivery capabilities](docs/advanced.md)
- [Integration guide](docs/integration.md)
- [Simple example](examples/simple/devtool.toml)
- [Change history](CHANGELOG.md)

Only execute configurations from projects you trust. Logs and history are private per-checkout operation records, not build artifacts. Do not pass credentials as command arguments; use the project's existing secret mechanism.

### Portable firmware adapter dispatch (integration module)

The optional generic firmware dispatcher consumes an independent adapter
SHA-256 approval and a portable firmware directory (or an already cached
adapter for lifecycle operations). It does not interpret application roles or
perform deployment itself. Explicit dispatch is separate from ordinary
configured tasks. The shared CLI registration is integrated with the output
layout work; the handler is `devtool_core.cli.firmware.main(operation, argv)`.
An adapter is invoked via the ordinary Python interpreter with
`firmware OPERATION` and the explicit user arguments. The cache is private,
content-addressed and reverified before use. Plan-only and dry-run never write
the cache. A digest claimed only by the package is not trust.

### Interactive SSH authentication for cooperating remote adapters

The existing key/agent authentication remains the default. For an explicitly
selected adapter or forwarded remote task using `--host user@host`, append
`--ssh-auth password` to open a single foreground OpenSSH master connection.
OpenSSH prompts on the controlling terminal (including first-use host-key
confirmation); verify the fingerprint independently. Alternatively, `--passwd
'<password>'` or `--passwd='<password>'` selects one-shot non-interactive
password authentication of a previously verified host. The literal CLI may
be exposed in local process arguments and shell history: prefer the interactive
form or `--passwd-file /path/to/private-password` (regular file, current user,
mode 0600/0400 or normal Git checkout 0644/0664, not world-writable, one UTF-8 line, optional final newline). The file path and
value are stripped before task planning/dispatch and delivered only
to the local OpenSSH askpass pipe; never to child argv, logs, configuration,
firmware, or a credential file. Read-only plans and `--plan-only` never
open the password session. Remote dry-run/preflight operations that actually
query the host can authenticate.

Cooperating local adapters consume `runtime.ssh_session.session_options(host)`
for both SSH and rsync, using the exact bound default-port target. They must
explicitly accept `--ssh-auth password` at portable adapter dispatch; historical
adapters without this protocol are not silently used. A private mode-0700 Unix
socket is scoped to the command and removed after exit/failure. Host-key
verification stays enabled; a dead socket fails closed, not another login.
Native SSH target tasks and the generic remote preparation/transfer runtime
use the same controller-side session. A native task resolves its host and
port from the selected configuration; a single password session is scoped
to exactly one endpoint. Password authentication does not itself install
Devtool on a remote host. Cross-version portable adapter migration is not
provided: retire the old instance and install a newly sealed package.

Device TOML files support ordinary Git checkout modes (0644 and 0664). Devtool reads them without changing permissions. An optional device host key enables strict SSH verification without per-user enrollment. See [managed device inputs](docs/configuration.md#managed-device-inputs) for optional target selection, offline checks and declaration export.

[Managed Compose delivery](docs/managed.md) supports independently verified packages and target-side transactions. The controller measures up to four distinct layers at once. The target streams cached image members into Docker without staging a full tar file. Deploy retries require identical private input files. Updates retain the installed bindings.
For a new deployment on the same host, an explicit `--cache-from /absolute/retired-instance` can reuse verified OCI bytes from another retired project. Each project retains its own ledger and cache.

Managed firmware projects declare `firmware.topology` once and an `image_key` on each deployment task. See the [device example](examples/device-project.toml).

## Component builds and portable releases

Use [the component example](examples/component.toml) to plan a project-owned
compiler command and image command. The example uses illustrative repositories
and digests. See [the configuration reference](docs/configuration.md#component-projects)
for mounts and operation semantics.

```sh
./devtool -c examples/component.toml validate
./devtool -c examples/component.toml plan build
./devtool -c examples/component.toml plan build web
```

Declare source-relative `image.inputs` alongside the image command. The controller supplies build directories and packaging parameters through the environment. The component owns incremental compilation. Each invocation exports a fresh
target. The controller can verify independent schema 2 firmware with
`devtool artifact verify-firmware --image DIR --expected-root SHA` using an
approved root obtained separately.
