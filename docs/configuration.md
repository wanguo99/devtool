# Configuration reference

Devtool reads `devtool.json` from the current directory or an ancestor, or from the path supplied to `--project`. Relative task paths use the configuration directory as the project root.

Copy [the reusable configuration template](../templates/devtool.json) into a new project as `devtool.json`. The template contains a minimal `commands` object with a harmless doctor command. Add optional JSON objects and fields only as needed; see the [complete example](../examples/complete/devtool.json). At least one task is required; an empty object does not implicitly select any project action. JSON is the only accepted configuration format; duplicate object keys, non-finite constants and a non-object root are rejected. Run `devtool validate` and `devtool plan` for the intended action before executing it.

## Minimal commands

```json
{
  "commands": {
    "build": "make -j8",
    "deploy": ["./scripts/deploy.sh"],
    "status": "docker compose ps",
    "check": [
      ["make", "check"],
      ["make", "test"]
    ]
  }
}
```

Every key is a task name. Quoted keys with dots support modules (`"build.web"`). Values may be:

- A single shell-like command string, parsed using shell quoting rules into words.
- A flat array of strings representing one argument vector.
- An array of argument arrays for multiple commands to execute sequentially.

There is no implicit shell, glob expansion, variable expansion, pipeline or redirection. For shell syntax use a checked-in script or an explicit argument array such as `["sh", "-c", "check && build"]`. The latter is deliberately executable shell code, so keep it in reviewed, trusted project configuration. Use literal argv for parameters that must remain single arguments.

## Module-oriented tasks

Use one object per module inside `tasks` when it has independent source, build, clean and deploy operations. For example:

```json
{
  "tasks": {
    "gnb": {
      "source": {
        "url": "https://example.invalid/gnb.git",
        "path": "source/radio/gnb",
        "branch": "main",
        "groups": ["radio"]
      },
      "build_commands": [
        ["cmake", "-S", ".", "-B", "build"],
        ["cmake", "--build", "build", "-j8"]
      ],
      "clean_commands": [
        ["cmake", "--build", "build", "--target", "clean"]
      ],
      "deploy_commands": [
        ["docker", "compose", "up", "-d"]
      ]
    },
    "core": {
      "source": {
        "url": "https://example.invalid/core.git",
        "path": "source/core",
        "branch": "main"
      },
      "build_commands": [
        ["make", "-j8"]
      ],
      "deploy_commands": [
        ["docker", "compose", "up", "-d"]
      ]
    }
  }
}
```

These are illustrative project commands, not a universal radio or core network build recipe. Replace URLs and commands with reviewed project-specific inputs. Devtool expands these declarations into ordinary task names such as `build.gnb` and native source tasks; it does not require a new backend.

| Field | Meaning |
| --- | --- |
| `source` | Optional Git/Docker/local source object. Every source belongs to a named task; no top-level source catalog. Default `"type": "git"`: `url`, `path`, `aliases`, `branch`, `revision`, `submodules`, `groups`, `default`. Git checkout paths are fixed and project-relative; `source/<name>` is the default. Explicit `"type": "docker"`: `url` (tagged image or SHA-256 digest), optional `platform`, `groups`, `default`. Omit `url` for an existing local component, e.g. `"source": {"path": "frontend"}`. Docker/local commands without a source path default to the project root. |
| `build_commands`, `clean_commands`, `deploy_commands` | Optional command lists. Use nested argv arrays or a command string/list of command strings, as in ordinary task `commands`. |
| `test_commands`, `start_commands`, `stop_commands`, `status_commands`, `logs_commands` | Optional additional independent operations. |
| `cwd` | Common working directory for local operations, defaulting to `source.path`. Set to `"."` to run project-root commands. |
| `env` | Common non-secret environment for module operations; inherits `defaults.env`. |
| `groups` | Optional group names for all module operations, combined with `source.groups`. Use a group name different from another module's name; `all` is reserved. |
| `default` | Whether the module participates in default `all` operations (default true). An inline `source.default` can also specify the selection. |
| `source_dependencies` | Optional list of other downloadable task names in `tasks`. Download/update includes their transitive source dependencies once; references to disabled, unknown or cyclic source tasks are rejected. It does not imply build/deploy dependencies. |
| `status` | `"enabled"` (default) or `"disabled"`. A disabled task is excluded from all native execution and group selection, including explicit selection. Its state/name are checked but its inactive recipe and source layout are not resolved until enabled. `list` and `validate` report disabled names. Use `status_commands` for the service status operation. The aggregate `tasks.all` object is not a disableable module. |
| `forward_args` | Optional boolean (default false). For a single-command operation, pass additional business arguments without requiring `--` or duplicate option declarations. Put the module name before business flags. Engine controls remain reserved; after `--` all arguments are literal. A group with a single such member aliases that member; multi-member groups require an explicit single-command recipe to forward arguments. |

Run `devtool download gnb` (an alias of `clone gnb`), `devtool update gnb`, `devtool build gnb`, `devtool clean gnb`, or `devtool deploy gnb`. Local-only modules without a downloadable source or source references have no download/update operation. `devtool build radio` selects modules in group `radio`; `devtool build all` or simply `devtool build` selects default modules containing a build recipe. Similarly, download/update groups are generated by the existing native source engine. All operations run in configuration declaration order unless explicit task dependencies specify another order; shared source tasks are executed once. An independently non-default source referenced by a default module is included in the default source download. A module with `"default": false` is still available by explicit name or group. Unlike this opt-in selection, `"status": "disabled"` removes all native operations; requiring a disabled source is an error. Disable individual task objects, not a dedicated group. A nested `"all": {"build_commands": [...], "deploy_commands": [...]}` object inside `tasks` can override the generated default operations, without dotted task keys. It declares aggregate recipes only, not a source. An explicit full group task such as `build.radio` can override a generated group. When clone is native, `download` aliases its groups; if clone is delegated, module configurations retain their own native download tasks unless download itself is delegated.

Keep stages independent: no implicit download, clean, build, test or service activation is added to another operation. `clean` executes exactly the configured commands, never inferred file deletion. `validate`, `plan` and `--check` remain read-only. Native Git clone preserves existing checkouts and update fetches without changing HEAD. Docker sources execute `docker pull` for both download and update, without implicit building, exporting or running containers. See [source preparation](sources-artifacts.md#source-preparation) for type-specific fields and policies.

For more advanced operations, use an optional nested operation table with the ordinary [task fields](#full-task-settings):

```json
{
  "tasks": {
    "gnb": {
      "deploy": {
        "dependencies": ["build.gnb"],
        "target": "lab",
        "commands": [
          ["docker", "compose", "up", "-d"]
        ],
        "transfers": [
          {
            "kind": "rsync",
            "target": "lab",
            "source": "dist/gnb",
            "destination": "stage/gnb"
          }
        ]
      }
    }
  }
}
```

This replaces a simple deployment recipe; alternatively retain `deploy_commands` in the module table and use the nested table for its other settings. Do not supply both command lists or both commands and step tables. Remote actions default to the named target's workdir, with optional `cwd` override. Artifact/transfer paths remain project-relative per the existing task contract. Ordinary named task objects with `commands`, the `commands` object still work and can coexist with module-oriented task tables. Do not define the same module action twice or delegate that action to `[backend]`.

## Delegate an existing project backend

Projects that already expose their own CLI can avoid duplicate argument schemas:

```json
{
  "backend": {
    "command": ["python3", "-m", "my_project"],
    "actions": ["clone", "update", "build", "deploy"]
  },
  "tasks": {
    "component": {
      "source": {
        "url": "https://example.invalid/component.git",
        "branch": "main"
      }
    }
  }
}
```

`command` is one command string or argv array, and `actions` is a nonempty list of unique action names. Each creates a single recorded task. `devtool build api --jobs 8` passes `build api --jobs 8` to the backend; modules, values, unknown options and `--help` belong to the backend, not a duplicate Devtool mapping. The engine reserves `--dry-run`, `--check`, `--json` and `--set NAME=VALUE`; any argument after an explicit `--` is passed literally to the backend, including otherwise reserved flags. `devtool plan build api --jobs 8` is read-only and shows the exact outer invocation. `--check` checks that invocation's local prerequisites, not arbitrary backend internals. Use a backend-specific plan when one is needed. The command still receives the ordinary default environment and is executed in the project root, under the normal project lock, with the same logs and exit status handling.

Do not define an explicit task or alias under a delegated action's name (including dotted modules). Engine-owned commands remain reserved. Nondelegated commands/tasks and typed parameters continue to work unchanged. When `clone` or `update` is delegated, its native generated source tasks are suppressed; the existing backend may read source objects from the same `tasks` declarations and implement its own layout, submodules or dependencies. It must honor task status when interpreting its business-specific selection arguments. Module-oriented configurations also retain independent native download tasks when clone is delegated, unless download itself is delegated. When neither is delegated, native source tasks work as before.

## Project metadata and modules

```json
{
  "schema": 1,
  "project": {
    "name": "my-project"
  },
  "defaults": {
    "module": "all",
    "env": {
      "BUILD_ENV": "release"
    }
  },
  "commands": {
    "build.web": "pnpm build",
    "build.server": "./mvnw package"
  },
  "tasks": {
    "build.all": {
      "dependencies": ["build.web", "build.server"]
    }
  }
}
```

`devtool build web` resolves `build.web`. If no module is supplied, `devtool build` looks for `build.all` (or the configured default module) and then `build`. `devtool task NAME` selects the exact task or alias; `devtool NAME` is the usual shorthand for arbitrary custom operations. Tool-owned commands `init`, `list`, `validate`, `plan`, `task`, `exec`, `history`, `show` and `artifact` take precedence; use `devtool task NAME` if a configured name overlaps one of them.

## Transfer history

```json
{
  "transfer_history": {
    "enabled": true,
    "path": ".devtool/transfer-history.jsonl",
    "max_records": 1000
  }
}
```

| Field | Type | Default | Meaning |
| --- | --- | --- | --- |
| `enabled` | boolean | `false` | Enable the independent transfer journal. |
| `path` | string | `.devtool/transfer-history.jsonl` | Local file; relative to the configuration directory or an absolute path. |
| `max_records` | positive integer | `1000` | Keep the newest records, evicting the oldest on each write. |

Only execution creates the journal and its parent directory; `validate`, `plan` and `--check` never write it. The enabled plan shows the settings and known transfer metadata. Existing configurations and plans are unchanged when the feature is disabled. Disabling it stops future writes without deleting the existing file. A smaller retention limit takes effect on the next recorded transfer. Pick a path outside any synchronized/staged tree if you do not want the journal to be copied to a target.

### What is recorded

- A direct rsync client command gets `--stats` and `--no-human-readable` with `LC_ALL=C` for exact counts, including direct commands run using `devtool exec` with a project configuration. With normal rsync syntax, source/destination operands and send/receive/local direction are recorded. These are the requested file or directory names, not a list of every changed file; an unfamiliar option syntax may omit path labels. A local copy is marked `direction: "local"`.
- Native `rsync` staging and `oci-delta` image staging report their source directory or image, named target, destination and rsync counters. An already-present OCI candidate is marked `measurement: "skipped"` with zero rsync bytes; SSH identity checks are not counted.
- Any configured command or delegated backend can contribute rsync reports through its normal stdout/stderr. To get exact counters, forward the output of `LC_ALL=C rsync --stats --no-human-readable ...` unchanged. The journal uses the task name (for example `deploy.api`) as the module label when it cannot see the script's inner paths. A complete report with exact `sent ... bytes received ... bytes` counts also works without `--stats`. Quiet/suppressed, localized, abbreviated or missing statistics may be unavailable. Multiple reports in one step create separate entries.
- Named SSH commands, direct SSH/scp/sftp and Docker push/pull commands, native Registry transfers and tasks named or aliased as `deploy` or `deploy.*` are also recorded if no rsync report is available. Their byte fields are `null` rather than guessed. Devtool cannot measure arbitrary script subprocesses, Docker registry traffic or SSH connection overhead from their exit codes.

### Label individual transfers inside a backend

For a sequential project script or delegated backend, print a single line immediately before each rsync invocation, flush the line, and forward the actual rsync output:

```text
DEVTOOL_TRANSFER {"module":"api","sources":["dist/api/"],"destination":"dev@example.invalid:/staging/api/","direction":"send","target":"dev@example.invalid"}
```

For a direct rsync configured in a step, the optional `transfer_module` identifier overrides the task label for that step. It does not override actual transfer counters.

The marker accepts only optional nonempty string fields `module`, `destination`, `target`, `direction` (`send`, `receive`, `local`) and a string array `sources`. The label applies to the next observed rsync report; a new marker or step completion without a complete report records the pending transfer with unavailable counters. Invalid markers are ignored; they cannot supply counters, exit status, operation ID or executable commands. Emit one marker per rsync invocation and do not interleave concurrent report streams. The outer task and operation identity remain unchanged, so multiple module records for one deployment can be grouped by `operation_id`. Direct and native transfers continue to use their own plan metadata.

Each line is a JSON object. The common fields are `schema` (currently 1), `project`, `operation_id` (links to `devtool show`), `requested`, `task`, `step`, `phase`, `target`, `target_kind`, `kind`, UTC `started_at` / `finished_at`, `status` and `exit_code`. For a measured rsync report, `measurement = "rsync"`, `report_index`, `sent_bytes`, `received_bytes`, `total_bytes` and `dry_run` identify the report. `sources`, `destination`, `direction`, `image` and `remote_image` appear when known. Full statistics can also provide `files_transferred`, `transferred_file_bytes`, `literal_bytes` and `matched_bytes`.

**Byte semantics:** sent/received counters are exact rsync protocol bytes from the perspective of the rsync client (a named remote host for a command run there), including rsync metadata and negotiation, after any rsync compression. They exclude SSH/TCP/IP overhead and other commands' traffic, so they are not a cloud provider's precise billed network usage. An unchanged incremental sync can still exchange protocol bytes. File-size and literal/matched-data statistics are separate measures of logical uncompressed content; never add them to protocol bytes. Rsync dry runs may exchange negotiation bytes without copying files; filter `dry_run == true` when analyzing actual file transfers. When exact counters are unavailable, `measurement = "unavailable"` and missing counters/total are JSON `null`. A failed or timed-out operation may still have observed counters, and a completed rsync report does not imply that subsequent deployment activation succeeded.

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

```json
{
  "commands": {
    "prepare": "./scripts/prepare.sh"
  },
  "tasks": {
    "build": {
      "description": "Build the service",
      "dependencies": ["prepare"],
      "cwd": "backend",
      "commands": [
        "./mvnw verify",
        ["./mvnw", "package"]
      ],
      "env": {
        "BUILD_MODE": "release"
      },
      "timeout": 1800,
      "resources": ["project", "builder"],
      "artifacts": ["backend/target/app.jar"]
    }
  }
}
```

`"forward_args": true` optionally forwards business arguments to a single-command full task just as for module recipes. `commands` on a full task can be a single string or a sequence of command strings/argv arrays. Dependencies are task names (including shorthand commands), run once in order; cycles and missing names are rejected. `cwd` is project-relative, `artifacts` is always relative to the project root, and `timeout` is per command. `resources` defaults to `["project"]`; use an explicit empty array for independent read-only operations. Use `secret_env = { CHILD_KEY = "HOST_KEY" }` to reference an existing host environment value without storing its value. The runner records verified outputs, not necessarily newly produced files. See [advanced reference](advanced.md) for logging, secret handling and optional target/transfer/provider fields.

## Parameters and argument forwarding

For existing scripts, prefer forwarding options without changing the config:

```json
{
  "commands": {
    "build": "./scripts/build.sh"
  }
}
```

```sh
devtool build -- --platform arm64 --jobs 8
```

Arguments following `--` are appended verbatim only to the selected task's sole command. A multi-command task or dependency-only group cannot receive forwarded arguments. No arguments are added to dependency tasks. `devtool plan build -- --platform arm64` shows exactly what will execute. Do not send secrets as argv.

For reusable defaults and validated choices, declare non-secret typed parameters:

```json
{
  "parameters": {
    "mode": {
      "type": "string",
      "default": "release",
      "choices": ["release", "debug"]
    },
    "jobs": {
      "type": "integer",
      "default": 4
    }
  },
  "commands": {
    "build": ["make", "MODE={{mode}}", "-j{{jobs}}"]
  }
}
```

Use `devtool build --set mode=debug --set jobs=8`. Supported types are `string`, `integer`, `boolean` (default type is string). A referenced parameter without a default is required. Each placeholder is substituted within an individual argument without a second round of parsing. Unknown and unused overrides fail, so misspelled flags do not silently change behavior. Parameters may also be used in declared task paths, non-secret environment fields and optional target/transfer settings.

Write `{{{{` and `}}}}` to produce literal double braces in configured strings. For example, Docker's Go template can be passed as `["docker", "inspect", "--format", "{{{{.State.Status}}}}", "{{container}}"]`. After planning, Docker receives `{{.State.Status}}` and the resolved container name as separate arguments. Values supplied by parameters or forwarded after `--` remain literal data; they are not parsed as Devtool placeholders.

## Aliases and checks

```json
{
  "commands": {
    "source.fetch": "git fetch origin"
  },
  "aliases": {
    "update": "source.fetch"
  }
}
```

Aliases map to existing task names. `update` is not assigned a built-in behavior: each project defines the meaning it intends. Use `devtool validate` to validate the schema and dependency graph, `devtool list` to discover tasks, and `devtool plan COMMAND` before operations whose effects should be reviewed. `--check` reports local preflight status without execution, and `--json` emits a structured operation result for automation. All commands return a nonzero exit status on failure.

## Optional source and artifact declarations

Each downloadable task object generates grouped download/clone/update operations. Full tasks may declare `tools`, `requires`, `images`, `manifest` and `verify_manifests` for local input and immutable build-output checks. See [source groups and artifact contracts](sources-artifacts.md).

## Advanced workflows

Projects can define native CLI option names via `[options]`, computed defaults via `derive`, conditional tasks/steps via `when`, independent step tables and explicit failure/cleanup commands. See [workflow reference](workflows.md).
