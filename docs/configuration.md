# Configuration

Place TOML entries under `configs/build/` and `configs/deploy/`. Names use lowercase alphanumeric segments separated by hyphens. All names must be unique across both directories. Each entry includes its own directory's `build-baseline.toml` or `deploy-baseline.toml` by file name. A baseline may be empty. It cannot include another document. Tables merge by key. Duplicate fields including arrays fail validation.

## Profiles

Use `config set --build-profile demo --deploy-profile lab` to save two relative links in `output/`. The short forms are `-b` and `-d`. Specify one option to change just that selection. Omit its name to open a menu. Bare `config set` opens both menus. Use `config show` to inspect saved selections and `config clear [-b] [-d]` to clear one or both. Bare `config clear` clears both.

Other commands use a requested profile for one invocation and read the saved default for each omitted option. Use the TOML file stem as the name. Supply each option once.

| Command | Available profiles |
| --- | --- |
| `source` actions, `build`, `clean`, `distclean` | `-b NAME` |
| `deploy install`, `deploy update` | `-b NAME` for the local image and target directories, `-d NAME` for the deployment |
| Other `deploy` actions | `-d NAME` |
| `list` without a scope | Either or both |

A temporary build leaves the next deployment's default unchanged. To deploy its outputs, repeat the build profile on the installation or update command. For example, preview a file update with `deploy update defaults -b demo -d lab --dry-run`.

## Task discovery

`help [COMMAND [ACTION]]` uses the same parser as `--help` and needs no configuration. `list` reads the saved selections and reports unset entries. Choose a scope to read just one kind of configuration. Scoped queries accept only the matching profile.

| Command | Configuration | Output |
| --- | --- | --- |
| `list source [-b NAME]` | BUILD | Git and Docker inputs with default download flags. Only Git inputs support update and remove. |
| `list build [-b NAME]` | BUILD | Default dependency order, then explicit tasks, available cleanup commands and named groups. |
| `list deploy [-d NAME]` | DEPLOY | Service modules and configured actions, followed by file tasks supporting update. |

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
artifacts = [{from = "bin/", to = "sample/bin/"}]

[tasks.sample.source]
url = "https://example.invalid/sample.git"
branch = "main"
submodules = true

[tasks.all]
dependencies = ["sample"]
```

Use `source download [NAME]` to populate missing checkouts and direct submodules. Use `source update [NAME]` for clean fast-forward updates. `source remove NAME` requires an independent checkout and known published work. Publication checks depend on local origin tracking refs. For fixed images set `type = "docker"`, `platform` and a digest-qualified `url` in the source table. Set `default = false` in a source table to require explicit selection.

## Build

`build [NAME] [--jobs N] [--debug | --release]` visits dependencies in declaration order once per invocation. The default root is `all`. Each executed command starts with a `======== ACTION-NAME ========` heading. Aggregates and skipped commands have no heading. Task names `compile`, `clean` and `distclean` are reserved. The build mode defaults to release. Commands receive the mode in `BUILD_PROFILE`. Local commands also receive the configuration file path in `DEVTOOL_CONFIG`. Set `BUILD_JOBS = "8"` in the BUILD `[env]` table to choose a positive job count. `--jobs N` overrides this setting for one invocation. Without either setting the engine uses one job. `clean` invokes configured clean commands in reverse order. `clean NAME` invokes only that task. `distclean NAME` runs only that task's optional `distclean`. With no name, distclean runs those commands in reverse default order and then removes the selected project's build, target and image directories. Failure stops cleanup before shared directories are removed. Tasks outside the default graph require explicit selection.

Public env values are literal. Ordinary fields support one substitution pass for `$NAME` and `${NAME}`. Undefined variables report the field and name. Bash executes trusted command strings with errexit and pipefail in SOURCE_DIR. BUILD_DIR defaults to SOURCE_DIR. Explicit build directories are relative to `output/NAME/build/`. `DEVTOOL_HOST_BUILD_DIR` gives commands the absolute controller path corresponding to `BUILD_DIR` for display in diagnostics. `DEVTOOL_CWD` records the absolute controller directory from which the user invoked Devtool. Use it to display relative paths in local or containerized tasks. Write files under `BUILD_DIR`. A configured builder_image runs locally with networking disabled and a read-only /source when /build is separate. On Ctrl+C, Devtool removes the current builder by its container ID before returning 130. SIGTERM requests the same cleanup and returns 143. The project retains its build directory. Local tasks can use DEVTOOL_CONFIG, DEVTOOL_TARGET_ROOT and DEVTOOL_IMAGE_ROOT. Image generation is an ordinary task.

Each artifact maps a file, directory tree or final-component file pattern from BUILD_DIR into the project's target directory. Existing unrelated files remain. Missing inputs, duplicate file destinations, unsafe links and command failures stop execution. Errors use stderr and a nonzero exit code. Earlier writes remain in place.

## Deploy

Try the [synthetic entry](../examples/basic/configs/deploy/lab.toml) from the source tree.

```sh
./devtool --project examples/basic config set -d lab
./devtool --project examples/basic deploy ps example -a --dry-run
./devtool --project examples/basic config clear -d
```

The deployment entry declares a device, a deployment and a set of modules. The dependencies of `tasks.all` list each service module once. An explicit module selects just its services. Each service declares an image key, a container and a command. The generated Compose entry runs the command and optional check through the container's shell. Only fields bound through `deployment.public` participate in variable substitution. Keep connection credentials and private file data out of the public table.

Use `--dry-run` to see the selected modules, services and image keys without opening a connection. Install and update previews report `file_tasks` and `requires_files`. They check that the selected BUILD has an image directory for service transfers and a target directory for file transfers. They do not inspect local file contents or remote availability.

Define the shared `load`, `install` and `update` commands in [deployment.commands](../examples/basic/configs/deploy/deploy-baseline.toml). An `install` or `update` string on `[tasks.NAME]` overrides its shared command. Commands are trusted remote shell programs. The engine runs each with `/bin/sh -ec` in `deployment.root`. Only select configurations you trust. The service-level `command` runs inside the container.

| Shell input | Meaning |
| --- | --- |
| `IMAGE`, `TAR` | Tag from docker save and relative target tar path for the shared load command |
| `COMPOSE_FILE`, `COMPOSE_PROJECT_NAME` | Module-specific file and project name |
| `ACTION`, `SERVICE`, `CONTAINER` | Requested operation, service key, container name |
| `STATE`, `ONESHOT` | Pre-operation Docker state or missing, and 1 for initialization tasks or 0 otherwise |

The example uses immutable, content-specific tags. Replace its load command with `docker image load -i "$TAR"` when reusing mutable tags. Keep each operation scoped to `"$SERVICE"`. The engine stops on failure and does not attempt a rollback.

The [container actions](managed.md#docker-over-ssh) use each service's `container.container_name` directly. They have no configurable shell commands. Their previews include a `commands` array of Docker argument lists.

For [image listing](managed.md#remote-images), `deployment.image_prefix` optionally prepends a literal prefix to each service image key. For example, `image_prefix = "team/"` maps `demo` to `team/demo`. Omit it to use the key directly. It affects only task-based listing. Install and update still read actual tags from the tar archives.

Builder commands receive `BUILD_USER` and `BUILD_HOST` from the controller. Project scripts may use them for artifact metadata.

## File tasks

The [lab entry](../examples/basic/configs/deploy/lab.toml) stores operator-editable files outside the instance's Compose working directory. The relevant fields are shown below.

```toml
[deployment]
root = "/var/tmp/demo"
data_root = "/var/tmp/demo-data"

[deployment.public]
DATA = "deployment.data_root"

[tasks.defaults]
files = [{from = "hello/", to = "options/"}]

[tasks.example]
requires_files = ["options/message"]

[tasks.example.services.demo.container]
volumes = ["${DATA}:/settings:ro"]
```

Each file task contains only a nonempty `files` array. Leave these tasks out of service dependencies and `tasks.all`. Each `from` is relative to the selected BUILD's target directory. Each `to` and `requires_files` path is relative to `deployment.data_root`. Use a trailing slash on both sides for directory trees, neither for individual files. Destination paths must be disjoint. Keep paths canonical and avoid symbolic links. A required path must match one file destination or fall under one directory destination.

* `deploy install` copies missing files from every file task before publishing services. Installing one module copies complete tasks associated with its required paths.
* `deploy update example` checks required files before changing the device. A missing file stops the update and identifies the task to run. Service updates never copy file tasks.
* `deploy update defaults` copies only missing files. It needs no images, leaves existing files and extra files alone and runs no container commands. Restart services separately if needed. Other actions apply to service modules only.

See [deployment and recovery](managed.md) for permissions and shared directories.
