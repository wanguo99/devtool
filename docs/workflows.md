# Configurable multi-step engineering workflows

The simple `[commands]` interface remains sufficient for most projects. More complex existing tools can be expressed using the same engine instead of adding hard-coded project argument parsers or Python providers.

## Project-specific switches and defaults

```json
{
  "parameters": {
    "platform": {
      "default": "arm64"
    },
    "jobs": {
      "type": "integer",
      "derive": "half_cpus"
    },
    "profile": {
      "default": "release",
      "choices": ["debug", "release"]
    },
    "tag": {
      "derive": "utc_tag"
    }
  },
  "options": {
    "platform": "platform",
    "jobs": "jobs",
    "tag": "tag",
    "debug": {
      "parameter": "profile",
      "value": "debug"
    },
    "release": {
      "parameter": "profile",
      "value": "release"
    }
  },
  "commands": {
    "build": ["./scripts/build.sh", "--platform", "{{platform}}", "--jobs", "{{jobs}}", "--profile", "{{profile}}", "--tag", "{{tag}}"]
  }
}
```

`devtool build --platform arm64 --debug` now uses project-configured option names. Repeating a parameter through different flags (for example `--debug --release`) is rejected. The project may still use `--set` or the single-command argument forwarding delimiter `--`. Reserved engine options such as `--check`, `--json`, and `--dry-run` keep their engine semantics; use explicit named tasks or forwarding for legacy options that conflict.

Derived defaults are `half_cpus` (integer, half the available CPU affinity count with minimum 1), `host_arch` (string, `amd64`/`arm64` where recognizable), `utc_tag` (string, UTC timestamp with microsecond precision), `project_root` (string), `home` (string), and `uid` / `gid` (integer). A derived default is evaluated once per plan when referenced. Provide an explicit tag to select the same candidate in separate build/deploy operations.

Derived defaults can also use declarative objects, with no project code execution:

| Derivation | Example |
| --- | --- |
| File existence | `{"kind":"file_exists","path":"/etc/example","exists":"native","missing":"other"}` |
| First usable value | `{"kind":"first","parameters":["provided","generated"],"skip":[""]}` |
| Value mapping | `{"kind":"map","parameter":"mode","values":{"auto":"local"}}` (unmapped values pass through) |
| Format a string | `{"kind":"format","template":"prefix-{{tag}}"}` |
| Quote a single shell word | `{"kind":"shell_quote","parameter":"path"}` (only for an explicit shell command argument) |

References are resolved lazily per plan; cycles and unknown references are rejected. No command is executed to resolve these defaults.

## Conditional tasks and independently configured steps

```json
{
  "parameters": {
    "profile": {
      "default": "release"
    },
    "host_arch": {
      "derive": "host_arch"
    }
  },
  "tasks": {
    "compile.native": {
      "when": {
        "host_arch": "arm64"
      },
      "commands": ["./scripts/build-native.sh"]
    },
    "compile.cross": {
      "when": {
        "host_arch": "amd64"
      },
      "commands": ["./scripts/build-cross.sh"]
    },
    "build": {
      "dependencies": ["compile.native", "compile.cross"],
      "steps": [
        {
          "command": "./devtool artifact strip --source out/debug --destination out/release",
          "when": {
            "profile": "release"
          }
        },
        {
          "command": "make check",
          "cwd": "tests",
          "env": {
            "CHECK_MODE": "{{profile}}"
          }
        }
      ]
    }
  }
}
```

Each `when` table requires all parameter conditions to match. A condition value can be one value or a list of accepted values (OR). Use `{"not": ""}` or `{"not": ["a","b"]}` for excluded values. A step may also declare ordered optional `"arguments": [{"argv": ["--debug"], "when": {"profile": "debug"}}]` groups; only matching groups are appended to its configured argument vector. Inactive dependency branches and their exclusive prerequisites are skipped. An explicitly requested disabled task is rejected. The static dependency graph must remain valid even when some tasks are conditional.

Full tasks can use either `commands` or `steps`. A step table provides one `command` (string or argv) and optional `cwd`, `env`, `secret_env`, `timeout`, `interrupt_policy`, `termination_grace_seconds`, `target` and `when`. Step environment values merge with task defaults; paths and targets follow the same validation rules. Transfer steps still precede the task's command steps, and task preflight/artifact checks cover the whole task. Extra forwarded arguments are accepted only if exactly one command step is active in the requested task.

## Recovery and cleanup

```json
{
  "tasks": {
    "deploy": {
      "verify_manifests": ["releases/candidate.json"],
      "commands": ["./scripts/activate.sh"],
      "on_failure": ["./scripts/restore-previous.sh"],
      "cleanup": ["./scripts/close-release-session.sh"]
    }
  }
}
```

These are explicit project commands, not an engine-invented rollback strategy. `on_failure` runs when a normal task command returns a known nonzero exit. `cleanup` runs after known command completion (success or failure). Recovery or cleanup never erases the operation's original failure; a failed cleanup after a successful command also fails the operation. Each step is recorded with its phase. Missing prerequisites, timeouts, interruption and an ambiguous SSH connection failure do not trigger recovery automatically. An SSH exit 255 records `INTERRUPTED_UNKNOWN` for reconciliation. Optional [interruption policy and grace](configuration.md#interruption-policy) let a command finish or clean up while its locks remain held; they do not enable automatic recovery. Project scripts should implement their own transaction/ownership and health checks; any database migration rollback must remain an explicit project decision.
