# Devtool

**One command execution engine, explicitly selected project configurations.**

Devtool simplifies development and operations by running project-defined commands. It does not prescribe a programming language, build system, deployment strategy, container runtime, or directory layout. Use your existing scripts and tools; let Devtool handle task ordering, execution, exit codes, plans and operation records.

## 1. Build or download the executable

Use the architecture-appropriate Linux executable. Build it with `./scripts/build-binary.sh` (Docker), or `./devtool build binary` in this source checkout. The output is `dist/linux-$(uname -m)/devtool`; see [binary distribution](docs/binary.md). Copy this single file into any project. The executable contains its Python runtime; configured external commands still require their project tools.

For source development the repository launcher requires Python 3.11+; no runtime third-party Python dependencies are needed. The executable discovers `devtool.json` in the current directory or an ancestor. `--project DIR` selects the project root, and `-c FILE` / `--config FILE` selects a JSON file relative to that root (or an absolute file). JSON is the only project configuration format; there is no TOML fallback. Python packaging metadata is unrelated.

## 2. Integrate Devtool into a project

For a new project, place the matching executable and the [configuration template](templates/devtool.json) at its root:

```sh
DEVTOOL_REPO=/path/to/devtool
cd /path/to/my-project
cp -n "$DEVTOOL_REPO/dist/linux-$(uname -m)/devtool" ./devtool
cp -n "$DEVTOOL_REPO/templates/devtool.json" ./devtool.json
```

The template is a valid minimal JSON document with one harmless `doctor` command. Add only the objects and fields you need. Optional settings and illustrative values are documented in the [configuration reference](docs/configuration.md) and [complete example](examples/complete/devtool.json); JSON has no comments, and no real target or credential is configured. The copy commands do not overwrite existing files; for an existing project, review its current launcher and configuration before replacing them.

The copied file contains:

```json
{
  "commands": {
    "doctor": ["uname", "-m"]
  }
}
```

Then check the result without running a build or deployment:

```sh
./devtool validate
./devtool list
./devtool plan doctor
```

`validate` checks the configuration and dependency graph; for configured build or deploy tasks, `--check` also checks local prerequisites. The minimal template validates immediately. An empty object has no configured tasks and does not validate. The sample script commands require the corresponding project scripts to exist. Alternatively, run `./devtool init` in a project without an existing config to generate a small active starter configuration.

### Multiple configurations in one source project

One source checkout can support several product features or target variants. Keep each configuration in its own JSON file; the project directory and command working directories stay the same. For example:

```text
project/
  devtool
  devtool.json -> configs/config-a.json
  configs/config-a.json
  configs/config-b.json
  scripts/
  source/
```

```sh
./devtool build                         # default file or symlink
./devtool -c configs/config-b.json download
./devtool -c configs/config-b.json build
./devtool config configs/config-b.json  # validate and switch the default
./devtool config                         # show the selected file
```

`config FILE` validates the file without executing its tasks, then atomically switches the default symlink. It does not overwrite a different regular `devtool.json`; move that file to a named configuration first if adopting profiles. `-c FILE` only affects the current invocation and does not change the default. Each configuration specifies its own commands, including ordinary script arguments such as a target platform. The engine does not interpret project features. The symlink's location or explicit `--project DIR` determines the project root, not the configuration's physical parent directory. Source paths, default command directories, providers and transfer-history paths remain relative to the project root. Local commands receive `DEVTOOL_CONFIG` (selected absolute JSON path) and `DEVTOOL_PROJECT_ROOT`; plans and operation records identify the selected file. Use the same project name for configurations sharing mutable resources and the same checkout. If different source branches must coexist, configure different source paths rather than automatically switching an existing checkout.

## 3. Configure the project's existing commands

If writing **`devtool.json`** from scratch, a typical web or service project could use:

```json
{
  "commands": {
    "build": "pnpm build",
    "test": "pnpm test",
    "deploy": "./scripts/deploy.sh",
    "update": "./scripts/update-service.sh",
    "start": "docker compose up -d",
    "stop": "docker compose stop",
    "status": "docker compose ps",
    "logs": "docker compose logs --tail 100",
    "backup": "./scripts/backup.sh"
  }
}
```

These are example commands; replace them with the commands your project already uses. No `[project]` table, plugin, backend, or additional file is required. `devtool init` can generate a starter config without overwriting an existing file.

### Describe each module in one JSON object

For a project with several independently downloadable, buildable and deployable modules, keep their source and action recipes together in the same `devtool.json`. Every downloadable source, including a dependency or an image with no build command, is a named object in `tasks`. There is no separate top-level source catalog. No per-module file, Python backend or plugin is needed:

```json
{
  "tasks": {
    "apps": {
      "frontend": {
        "source": {
          "url": "https://example.invalid/frontend.git",
          "branch": "main"
        },
        "build_commands": [
          [
            "pnpm",
            "--dir",
            "source/frontend",
            "build"
          ]
        ],
        "clean_commands": [
          [
            "pnpm",
            "--dir",
            "source/frontend",
            "clean"
          ]
        ],
        "deploy_commands": [
          [
            "rsync",
            "-az",
            "source/frontend/dist/",
            "dev@example.invalid:/srv/web/"
          ]
        ]
      },
      "backend": {
        "source": {
          "url": "https://example.invalid/backend.git",
          "branch": "main",
          "path": "vendor/backend"
        },
        "build_commands": [
          [
            "make",
            "-C",
            "vendor/backend"
          ]
        ],
        "clean_commands": [
          [
            "make",
            "-C",
            "vendor/backend",
            "clean"
          ]
        ],
        "deploy_commands": [
          [
            "bash",
            "scripts/deploy-backend.sh"
          ]
        ]
      }
    }
  }
}
```

The commands above are illustrative recipes; substitute the project's actual Git URLs and build/deploy tools. The nesting under `tasks.apps` defines group membership; no `groups` field is needed. Git downloads go to `source/<task-name>` by default, or exactly to the project-relative directory specified by `source.path`. Group nesting never changes that path. All module recipes run in the project root; pass an explicit directory argument to the command when needed.

**Keep recipes as simple as the operation allows.** A plain `make` or `make clean` belongs directly in JSON; for a component in another directory use `make -C path/to/component`. If deployment needs substantial platform-specific logic, use an ordinary project script (shell, Python, compiled executable, or another language) for that operation, rather than recreating its logic as JSON parameters or conditional steps:

```json
{
  "tasks": {
    "service": {
      "source": {"path": "service"},
      "build_commands": [["make", "-C", "service"]],
      "clean_commands": [["make", "-C", "service", "clean"]],
      "deploy_commands": [["bash", "scripts/deploy.sh"]],
      "forward_args": true
    }
  }
}
```

Here `scripts/deploy.sh` is relative to the project root. Devtool selects the module and action, runs the configured command and records its outcome. The script implements only that deployment, including any project-specific arguments, validation and rollback. It does not need to implement a second task dispatcher. No module-level `cwd` is needed. `devtool plan deploy service` shows the script invocation; it does not inspect or run the script.

Source downloaders are selected by `source.type`: omitted or `"git"` uses Git; `"docker"` pulls an explicitly tagged or digest-pinned image into the local Docker engine. Docker sources do not create a checkout directory, and their commands default to the project root.

```json
{
  "tasks": {
    "build-image": {
      "source": {
        "type": "docker",
        "url": "registry.example.invalid/team/builder:1",
        "platform": "linux/amd64",
        "default": false
      }
    }
  }
}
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

```json
{
  "tasks": {
    "app": {
      "source": {"url": "https://example.invalid/app.git"},
      "source_dependencies": ["library"],
      "build_commands": [["make", "-C", "source/app"]]
    },
    "library": {
      "source": {"url": "https://example.invalid/library.git"}
    },
    "old-app": {
      "status": "disabled",
      "source": {"url": "https://example.invalid/old.git"}
    }
  }
}
```

Disabled tasks do not generate executable operations or source downloads; they appear in `list` and `validate`. Declaring an enabled task's source dependency as disabled is an error.

The dedicated engineering commands are config, download, build, deploy, start, stop and update. `update` executes a configured service-update recipe (`update_commands`); it never implicitly fetches sources or restarts anything. Use `download --refresh` for source refresh. Additional operations (clean, status, tests, logs, maintenance) are configured tasks, available by name or through `task NAME`. Planning, validation and history remain generic inspection utilities.

Download, build, clean and deployment are separate phases, not implicit dependencies. Tasks can share source entries and use the existing dependency, target, artifact and transfer controls. See [module-oriented tasks](docs/configuration.md#module-oriented-tasks) for the complete fields and [example](examples/modules/devtool.json).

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

### Keep a bounded transfer history

Enable an optional journal in the project configuration to analyze deployment and file-transfer activity:

```json
{
  "transfer_history": {
    "enabled": true,
    "path": ".devtool/transfer-history.jsonl",
    "max_records": 1000
  }
}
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

```json
{
  "tasks": {
    "api": {
      "deploy": {
        "commands": [["./scripts/deploy-api.sh"]],
        "interrupt_policy": "drain",
        "termination_grace_seconds": 30,
        "timeout": 1800
      }
    }
  }
}
```

The first Ctrl-C or SIGTERM stops scheduling subsequent commands, but lets the current command finish while retaining the resource locks and streaming its output. A second interruption forces termination; the configured timeout continues to apply. The default `terminate` policy sends SIGTERM and allows three seconds (or the configured grace) before SIGKILL. The operation record distinguishes the cancellation/timeout from the observed process result and potentially unknown external outcomes. No automatic retry or rollback follows an interruption. See [interruption policy](docs/configuration.md#interruption-policy).

## 5. Combine commands into workflows when needed

A command may use a shell-like string, an explicit argument array, or multiple argument arrays. Strings are split into words, **not** evaluated by a shell. For pipelines or redirections, use a project script or explicitly specify `['sh', '-c', '...']` as an argument array.

```json
{
  "commands": {
    "test": [
      ["pnpm", "check"],
      ["pnpm", "test"]
    ],
    "build": ["pnpm", "build"],
    "deploy": "./scripts/deploy.sh"
  },
  "tasks": {
    "release": {
      "dependencies": ["test", "build", "deploy"]
    }
  }
}
```

```sh
./devtool release
./devtool plan release
```

Tasks execute once in dependency order and stop on the first failure. With more complex projects, add named modules, parameters, working directories or outputs only where required:

```json
{
  "commands": {
    "build.frontend": "pnpm build",
    "build.backend": "./mvnw package"
  },
  "tasks": {
    "build.all": {
      "dependencies": ["build.frontend", "build.backend"]
    }
  }
}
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
| `config/` | Project discovery, JSON decoding, validation and providers |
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

The fast suite checks the minimal JSON template, the complete example and optional extensions with valid, read-only plans.

For changes affecting image delivery or the executable, run the corresponding opt-in checks:

```sh
./devtool test docker
./devtool build binary
./devtool test binary
./devtool build wheel
```

Use the [existing-project compatibility matrix](docs/validation.md) to check changes against Smart Alarm, ZipPOS and NTN workspace without replacing their launchers or contacting a deployment host.

- [Reusable configuration template](templates/devtool.json)
- [Executable distribution and builds](docs/binary.md)
- [Source architecture and module boundaries](docs/architecture.md)
- [Migration coverage and ownership](docs/migration-coverage.md)
- [Real-project and ARM64 deployment validation](docs/validation.md)
- [Configuration reference](docs/configuration.md)
- [Conditional workflows, custom flags and recovery](docs/workflows.md)
- [Source groups, artifact manifests and strip](docs/sources-artifacts.md)
- [Advanced execution and delivery capabilities](docs/advanced.md)
- [Integration guide](docs/integration.md)
- [Simple example](examples/simple/devtool.json)
- [Change history](CHANGELOG.md)

Only execute configurations from projects you trust. Logs and history are private per-checkout operation records, not build artifacts. Do not pass credentials as command arguments; use the project's existing secret mechanism.
