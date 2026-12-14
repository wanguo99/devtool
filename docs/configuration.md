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

`build compile [NAME] [--jobs N] [--debug | --release]` visits dependencies in declaration order once per invocation. The default root is `all`. The default concurrency is one job and the default profile is release. `build clean` invokes configured clean commands in reverse order. `build clean NAME` invokes only that task. `build distclean` deletes the selected project's build and target directories and preserves image.

Public env values are literal. Ordinary fields support one substitution pass for `$NAME` and `${NAME}`. Undefined variables report the field and name. Bash executes trusted command strings with errexit and pipefail in SOURCE_DIR. BUILD_DIR defaults to SOURCE_DIR. Explicit build directories are relative to `output/NAME/build/`. A configured builder_image runs locally with networking disabled and a read-only /source when /build is separate. Local tasks can use DEVTOOL_CONFIG, DEVTOOL_TARGET_ROOT and DEVTOOL_IMAGE_ROOT. Image generation is an ordinary task.

Each artifact maps a file, directory tree or final-component file pattern from BUILD_DIR into the project's target directory. Existing unrelated files remain. Missing inputs, duplicate file destinations, unsafe links and command failures stop execution. Errors use stderr and a nonzero exit code. Earlier writes remain in place.
