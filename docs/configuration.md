# Configuration

Place TOML entries under `configs/build/` and `configs/deploy/`. Names use lowercase alphanumeric segments separated by hyphens. All names must be unique across both directories. Each entry includes a file from the same directory by name. Follow the chain to build-baseline.toml or deploy-baseline.toml. Baselines may be empty and cannot include another file. Cycles, symlinks and duplicate baseline fields fail validation. Child entries merge tables by key and replace same-type scalars and entire arrays. Use top-level `omit = ["demo.label"]` to remove an inherited field before merging. Unknown paths and baseline removals are rejected.

A parent can map a named string parameter to a field with an inline table, for example `label = { select = "mode", choices = { normal = "small", verbose = "large" } }`. Set `parameters.mode = "normal"` at the top level of the parent. A variant needs only the following lines. Missing, unknown and unused parameters fail validation.

```toml
include = "demo.toml"
parameters.mode = "verbose"
```

## Profiles

Use `config set --build-profile demo --deploy-profile lab` to save two relative links in `output/`. The short forms are `-b` and `-d`. Specify one option to change just that selection. Omit its name to open a menu. Bare `config set` opens both menus. Use `config show` to inspect saved selections and `config clear [-b] [-d]` to clear one or both. Bare `config clear` clears both.

Other commands use a requested profile for one invocation and read the saved default for each omitted option. Use the TOML file stem as the name. Supply each option once.

| Command | Available profiles |
| --- | --- |
| `source` actions, `build`, `clean`, `distclean` | `-b NAME` |
| `deploy install`, `deploy update` | `-b NAME` for the local image directory, `-d NAME` for the deployment |
| Other `deploy` actions | `-d NAME` |
| `list` without a scope | Either or both |

A temporary build leaves the next deployment's default unchanged. To deploy its outputs, repeat the build profile on the installation or update command. For example, preview a file update with `deploy update defaults -b demo -d lab --dry-run`.

## Task discovery

`help [COMMAND [ACTION]]` uses the same parser as `--help` and needs no configuration. `list` reads the saved selections and reports unset entries. Choose a scope to read just one kind of configuration. Scoped queries accept only the matching profile.

| Command | Configuration | Output |
| --- | --- | --- |
| `list source [-b NAME]` | BUILD | Git and Docker inputs with default download flags. Only Git inputs support update and remove. |
| `list build [-b NAME]` | BUILD | Default dependency order, then explicit tasks, available cleanup commands and named groups. |
| `list deploy [-d NAME]` | DEPLOY | Service modules and configured actions, followed by package tasks supporting install, update and clean. |

Listing works offline without checkouts, build outputs or a running target. It reports configured capabilities only. Service installation and update require a load command. Container actions include all selected containers, including one-shot services. Image listing supports service tasks. Image removal takes explicit Docker references, so it is not a task action.

## Source

```toml
include = "build-baseline.toml"

[env]
CODE = "source/sample"

[tasks.sample]
source_dir = "${CODE}"

build_dir = "sample"
build = 'make -j"$BUILD_JOBS" OUT="$BUILD_DIR"'
clean = 'make clean OUT="$BUILD_DIR"'
artifacts = [{from = "bin/", to = "target/sample/bin/"}]

[tasks.sample.source]
url = "https://example.invalid/sample.git"
branch = "main"
submodules = true

[tasks.all]
dependencies = ["sample"]
```

Use `source download [NAME]` to populate missing checkouts and direct submodules. New Git clones track only the configured branch and retain its full history. Use a branch name here. A tag alone cannot select a branch.

Profiles can share a checkout for sequential builds. Both download and update switch to the selected branch when the origin matches and the checkout and submodules are clean. For a missing local branch, Devtool fetches it from origin and adds it to a single-branch clone’s fetch rules so future Git fetches update it too. Existing wildcard fetch rules stay intact. Download preserves existing local branch tips and leaves edits on the already selected branch intact. Update requires published work and fast-forwards only. Build uses the current files directly. Run the source command again when returning to the previous profile, including after a temporary `-b` selection. Use separate checkouts for concurrent builds.

`source remove NAME` requires an independent checkout and known published work. Publication checks depend on local origin tracking refs. For fixed images set `type = "docker"`, `platform` and a digest-qualified `url` in the source table. Set `default = false` in a source table to require explicit selection.

## Build

Since 0.33, prefix previous artifact destinations with `target/`. The `build/` subtree is reserved. A host command receives `DEVTOOL_OUTPUT_ROOT`, `DEVTOOL_TARGET_ROOT` and `DEVTOOL_IMAGE_ROOT`. Optional `post_build` runs on the host after a successful build and before collection, in the same checkout with host paths. Builder commands have no host Docker socket. Build and deploy use exclusive and shared project locks respectively.

Host commands for `build`, `post_build`, `clean` and `distclean` run in a separate process group with the caller's standard streams. On Ctrl+C or SIGTERM, Devtool holds the project lock while the task group handles the signal. After a short grace period it sends SIGKILL to remaining group members. The command exits with 130 for SIGINT or 143 for SIGTERM. A cancelled task skips artifact collection and cleanup of published outputs.

Tasks must finish writing their outputs before a normal exit. They must manage any work they move to another process group, session or external daemon. A forced kill of Devtool itself prevents this cleanup.

Run `devtool docker export --image IMAGE --platform linux/arm64 --repository example --output PATH.tar` to export a local image and PATH.json. The default repository is the output stem. Exports use a content-specific tag and validate the platform, manifest and checksum. Set `deployment.verify_exports = true` to require matching records for selected Docker and tar.gz packages before deployment. Package records use NAME.json alongside NAME.tar.gz and contain sha256. The optional project field must match the BUILD name.


`build [NAME] [--jobs N]` visits dependencies in declaration order once per invocation. The default root is `all`. Each executed command starts with a `======== ACTION-NAME ========` heading. Aggregates and skipped commands have no heading. Task names `compile`, `clean` and `distclean` are reserved. Set project-specific build options in TOML commands or `[env]`. Local commands also receive the configuration file path in `DEVTOOL_CONFIG`. Set `BUILD_JOBS = "8"` in the BUILD `[env]` table to choose a positive job count. `--jobs N` overrides this setting for one invocation. Without either setting the engine uses one job. `clean` invokes configured clean commands in reverse order. `clean NAME` invokes only that task. `distclean NAME` runs only that task's optional `distclean`. With no name, distclean runs those commands in reverse default order and then removes the selected project's build, target and image directories. Failure stops cleanup before shared directories are removed. Tasks outside the default graph require explicit selection.

Public env values are literal. Ordinary fields support one substitution pass for `$NAME` and `${NAME}`. Undefined variables report the field and name. Bash executes trusted command strings with errexit and pipefail in SOURCE_DIR. BUILD_DIR defaults to SOURCE_DIR. Explicit build directories are relative to `output/NAME/build/`. `DEVTOOL_HOST_BUILD_DIR` gives commands the absolute controller path corresponding to `BUILD_DIR` for display in diagnostics. `DEVTOOL_CWD` records the absolute controller directory from which the user invoked Devtool. Use it to display relative paths in local or containerized tasks. Write files under `BUILD_DIR`. A configured builder_image runs locally with networking disabled and a read-only /source when /build is separate. On Ctrl+C, Devtool removes the current builder by its container ID before returning 130. SIGTERM requests the same cleanup and returns 143. The project retains its build directory. Local tasks can use DEVTOOL_CONFIG, DEVTOOL_TARGET_ROOT and DEVTOOL_IMAGE_ROOT. Image generation is an ordinary task.

Each artifact maps a file, directory tree or final-component file pattern from BUILD_DIR into the project output root (output/NAME). Existing unrelated files remain. Missing inputs, duplicate file destinations, unsafe links and command failures stop execution. Errors use stderr and a nonzero exit code. A task publishes only after its commands and staged file checks succeed. Clean removes that task’s recorded outputs.

## Deploy

Try the [synthetic entry](../examples/basic/configs/deploy/lab.toml) from the source tree.

```sh
./devtool --project examples/basic config set -d lab
./devtool --project examples/basic deploy ps example -a --dry-run
./devtool --project examples/basic config clear -d
```

The deployment entry declares a device, a deployment and a set of modules. The dependencies of `tasks.all` list each service module once. An explicit module selects just its services. Each service declares an image key, a container and a command. The generated Compose entry runs the command and optional check through the container's shell. Only fields bound through `deployment.public` participate in variable substitution. Keep connection credentials and private file data out of the public table.

Use `--dry-run` to see the selected modules, services and image keys without opening a connection. Install and update previews report `file_tasks` and `requires_files`. They check that the selected BUILD has an image directory for image and package transfers. They do not inspect local file contents or remote availability.

Define the shared `load`, `install`, `update` and `clean` commands in [deployment.commands](../examples/basic/configs/deploy/deploy-baseline.toml). An `install`, `update` or `clean` string on `[tasks.NAME]` overrides its shared command. Commands are trusted remote shell programs. The engine runs each with `/bin/sh -ec` in `deployment.root`. Only select configurations you trust. The service-level `command` runs inside the container.

| Shell input | Meaning |
| --- | --- |
| `IMAGE`, `TAR` | Tag from docker save and relative target tar path for the shared load command |
| `COMPOSE_FILE`, `COMPOSE_PROJECT_NAME` | Module-specific file and project name |
| `ACTION`, `SERVICE`, `CONTAINER` | Requested operation, service key, container name |
| `STATE`, `ONESHOT` | Pre-operation Docker state or missing, and 1 for initialization tasks or 0 otherwise |

The example uses immutable, content-specific tags. Replace its load command with `docker image load -i "$TAR"` when reusing mutable tags. Keep each operation scoped to `"$SERVICE"`. The engine stops on failure and does not attempt a rollback.

The [container actions](managed.md#docker-over-ssh) use each service's `container.container_name` directly. They have no configurable shell commands. Their previews include a `commands` array of remote argument lists. For `logs --since-start` this includes the shell command that resolves the start time on the target. Preview never inspects running containers.

For [image listing](managed.md#remote-images), `deployment.image_prefix` optionally prepends a literal prefix to each service image key. For example, `image_prefix = "team/"` maps `demo` to `team/demo`. Omit it to use the key directly. It affects only task-based listing. Install and update still read actual tags from the tar archives.

Builder commands receive `BUILD_USER` and `BUILD_HOST` from the controller. Project scripts may use them for artifact metadata.

### Cleaning services

`deploy clean [MODULE]` reads only DEPLOY and runs the configured clean command in reverse dependency order. Missing containers have `STATE=missing` and an empty `IMAGE`. For existing containers `IMAGE` contains the installed reference. `IMAGE_KEY` and `TAR` identify the configured archive. `LAST_IN_MODULE`, `LAST_SERVICE` and `ALL_SERVICES` are 1 on the last selected service in its module, on the last selected service overall and on a whole-project operation respectively. Otherwise each is 0. Keep cleanup confined to the selected resources. A package directory may still live under the working directory after service cleanup.

## File tasks

The [lab entry](../examples/basic/configs/deploy/lab.toml) demonstrates package commands and paths. File tasks are separate from service dependencies and `tasks.all`. Define all three shell commands on each file task. They run in the remote working directory with `DATA_ROOT`, `ACTION` and `TASK` set.

* `files` maps each gzip tar archive from BUILD's image directory to a relative path inside the remote working directory. The controller validates member paths and types, sends each archive with rsync and verifies SHA-256 before running the command.
* Set `format = "plain"` to stage individual regular files instead of the default `"tar.gz"` packages. Each `to` path must be under a declared directory. It names both the staged path relative to the working directory and the expected installed path relative to `DATA_ROOT`. The configured commands install the files, handle overwrites and clean up staging. Transfers verify checksums in both modes.
* `provides = ["options/"]` declares the exclusive destination directories under the instance data root. Packages may contain directories and regular files only. Declare required service inputs as `requires_files = ["options/message"]`.
* An optional `links = [{from = "options/message", to = "active/message"}]` creates a relative symbolic link under the data root after command success. Both paths are relative to that root. A service can declare `active/message` as its required path. Keep link destinations separate from extracted directories.
* `default_actions = ["install"]` selects packages during whole-project installation. Installing one module also selects packages needed by that module. The sample uses GNU tar to skip existing files. Install retains existing valid links. A mismatch against the selected required path stops service deployment.
* `deploy update defaults` explicitly executes the update command and replaces the declared links. The sample overwrites same-name files, including manual edits. Restart affected services separately. Service updates check required files before publishing images.
* `deploy clean defaults` executes the package cleanup command and removes declared links without a BUILD or a local package. The example removes the entire owned directory including manually added files. Stop dependent services first. A failed command stops execution without rolling back earlier writes.

Use separate instance data roots. Check `--dry-run` for packages and link mappings. Only use trusted configurations and packages. See [deployment and recovery](managed.md) for permissions.

### Existing Compose networks

A deployment can join an existing user-defined network with
`networks = { shared = { external = true, name = "example_shared" } }`
under `[deployment]`. Select the alias in the service container networks.
Verify ownership, subnet and free addresses before deploying. Offline previews
cannot inspect the daemon. Compose requires the network to exist. The declaring
project retains responsibility for its lifecycle. External networks accept only
those two keys. Built-in networks, external volumes and resource labels are rejected.

### Deployment agent

Set deployment.agent to an absolute host executable path and deployment.agent_inbox to a dedicated absolute transfer directory. With deployment.agent_only set to true the profile rejects direct deployment operations. Enroll only after verifying the service registry and recovery procedure. SSH uses the configured host key.

Use `deploy agent services`, `deploy agent service NAME`, `deploy agent history NAME`, `deploy agent logs NAME`, `deploy agent approval ID`, `deploy agent submit ID --approval SHA256` and `deploy agent receipt ID`. The executable receives an operation and optional identifier, and returns a JSON object with ok and data. An approved operation must return phase success to exit successfully. Query the same receipt after disconnect. Use `deploy agent upload ID --approval SHA256 --file PATH` to stage a single regular archive by SHA-256 via resumable rsync. Upload does not approve or execute a request. Add --dry-run for offline planning.

Use the exact approval digest returned by the agent for submit. The response must match both the request ID and approval digest. When an agent executable is configured and installed, direct mutations first query services. Its data object must contain projects and containers arrays of names. The registry maps each target to project, service, name and registration. Only an exact, entirely UNMANAGED selection may return to direct changes after handback. Direct image deletion is blocked while projects are registered. An unavailable installed agent blocks mutations. Offline previews never open SSH connections. Use agent_only for enrolled profiles and enforce permissions on the host separately.

For registered services, use ps and logs without native options. For install, update, start, stop, restart and rm specify --request ID --approval SHA256. The client checks all selected services and the operation against one ticket before submitting. Only install and update accept a joint ticket. Mixed ownership, unavailable agents and unconfirmed transitions block changes. Use agent_only on managed projects to fail closed even when the executable is missing.

Use deploy agent uploads ID --approval SHA256 before uploading. The client checks file identity and resume offset against the approved request. Exit 3 means waiting for verification. Use deploy agent verify ID --evidence SHA256 after the authorized verifier records the report. Re-read the receipt after a connection failure or a rollback. Running verification can include a second check of the restored generation.

Agent-configured profiles reject an unavailable executable. For fleets with hosts that have never enrolled, a profile can identify the authoritative enrollment directory with deployment.agent_enrollment under /etc. The host administrator must create that directory before enrollment and retain it across uninstalls, recovery and handback. The client checks its absence under a protected parent independently of the executable. Hosts without this guarantee must omit this option. On migrated profiles set agent_only to true. The rsync upload client requires --mkpath support.

For cross-site upgrades, use the coordinator on the trusted control host. Query each original request with deploy agent receipt. Exit 3 indicates reserved, waiting_verification or awaiting_commit, including commit_prepared and commit_recorded. Only success exits 0. Do not start another deployment while the batch is pending.

Set `deployment.shared = "helper"` to select a single-service project from
`shared.helper` in the deployment baseline. See [shared services](managed.md#shared-services).
