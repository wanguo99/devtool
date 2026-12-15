# Configuration

Place TOML entries under `configs/build/` and `configs/deploy/`. Names use lowercase alphanumeric segments separated by hyphens. All names must be unique across both directories. Each entry includes its own directory's `build-baseline.toml` or `deploy-baseline.toml` by file name. A baseline may be empty. It cannot include another document. Tables merge by key. Duplicate fields including arrays fail validation.

Use `config set --build demo --deploy lab` to save two relative symlinks under `output/`. Either option may be omitted for a single selection. An option without a name opens a menu. Bare `config set` opens both menus. Use `config show` to inspect the selection and `config clear [--build] [--deploy]` to remove links. Other commands accept a temporary `--config NAME`. Deploy install and update always read the saved BUILD name for the image directory.

## Source

```toml
include = "build-baseline.toml"

[env]
CODE = "source/sample"

[tasks.sample]
source_dir = "${CODE}"

[tasks.sample.source]
url = "https://example.invalid/sample.git"
branch = "main"
submodules = true

[tasks.all.build]
dependencies = ["sample"]

[tasks.sample.build]
build_dir = "sample"
build_command = 'make -j"$BUILD_JOBS" OUT="$BUILD_DIR"'
clean_command = 'make clean OUT="$BUILD_DIR"'
artifacts = [{from = "bin/", to = "sample/bin/"}]
```

Use `source download [NAME]` to populate missing checkouts and direct submodules. Use `source update [NAME]` for clean fast-forward updates. `source remove NAME` requires an independent checkout and known published work. Publication checks depend on local origin tracking refs. For fixed images set `type = "docker"`, `platform` and a digest-qualified `url` in the source table. Set `default = false` in a source table to require explicit selection.

## Build

`build compile [NAME] [--jobs N] [--debug | --release]` visits dependencies in declaration order once per invocation. The default root is `all`. The default concurrency is one job and the default profile is release. `build clean` invokes configured clean commands in reverse order. `build clean NAME` invokes only that task. `build distclean NAME` runs only that task's optional `distclean_command`. With no name, distclean runs those commands in reverse default order and then removes the selected project's build, target and image directories. Failure stops cleanup before shared directories are removed. Tasks outside the default graph require explicit selection.

Public env values are literal. Ordinary fields support one substitution pass for `$NAME` and `${NAME}`. Undefined variables report the field and name. Bash executes trusted command strings with errexit and pipefail in SOURCE_DIR. BUILD_DIR defaults to SOURCE_DIR. Explicit build directories are relative to `output/NAME/build/`. A configured builder_image runs locally with networking disabled and a read-only /source when /build is separate. Local tasks can use DEVTOOL_CONFIG, DEVTOOL_TARGET_ROOT and DEVTOOL_IMAGE_ROOT. Image generation is an ordinary task.

Each artifact maps a file, directory tree or final-component file pattern from BUILD_DIR into the project's target directory. Existing unrelated files remain. Missing inputs, duplicate file destinations, unsafe links and command failures stop execution. Errors use stderr and a nonzero exit code. Earlier writes remain in place.

## Deploy

Try the [synthetic entry](../examples/basic/configs/deploy/lab.toml) from the source tree.

```sh
./devtool --project examples/basic config set --deploy lab
./devtool --project examples/basic deploy status example --dry-run
./devtool --project examples/basic config clear --deploy
```

The deployment entry declares a device, a deployment and a set of modules. The dependencies of `tasks.all.deploy` define the complete scenario. An explicit module selects just its services. Each service declares an image key, a container and a command. The generated Compose entry runs the command and optional check through the container's shell. Only fields bound through `deployment.public` participate in variable substitution. Keep connection credentials and private file data out of the public table.

Use `--dry-run` to see the selected modules, services and image keys without opening a connection. Install and update previews require the saved BUILD and its image directory. The preview cannot verify package contents, restrictions or target availability. Install, update and start are blocked until these checks are available. Status, logs, stop and clean require a matching project, service, working directory and ownership label. Clean removes stopped containers in scope and retains data.
