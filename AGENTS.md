# Devtool maintenance

This repository contains the reusable task runner, not any application's build or deployment policy. Work from the repository root and read README.md, CHANGELOG.md, and the relevant tests before making changes.

## Source ownership

| Location | Responsibility |
| --- | --- |
| `src/devtool_core/model.py` | Shared configuration and execution-plan data contracts |
| `cli/`, `config/`, `planning/` | Command interface, configuration decoding, read-only planning |
| `execution/`, `runtime/` | Task orchestration, logs/state, process and system-tool adapters |
| `execution/transfer_history.py`, `runtime/rsync.py`, `config/transfer_history.py` | Transfer-history retention and accounting, direct rsync argument annotation, optional history configuration |
| `artifacts/`, `delivery/`, `sources/` | Artifact preparation, transfer protocols, Git source operations |
| `templates/devtool.json` | Reusable project onboarding configuration |
| `examples/` | Generic synthetic configurations; no application policy |
| `tests/unit/`, `tests/integration/` | Fast isolated tests and opt-in real-environment tests |

Package paths in the table are relative to `src/devtool_core/` unless a repository-relative path is shown. Follow [docs/architecture.md](docs/architecture.md) for the ownership and dependency boundaries.

## Implementation and integration principles

- Keep the source runtime dependency-free on Python 3.11+ and support the self-contained Linux executable. New internal helpers must work from both source and the packaged binary; do not assume `sys.executable` is Python. Verify binary-related changes with `./devtool test binary` on the local architecture. The primary interface is a minimal project-local `[commands]` table in `devtool.json`; Declare task selection, dependencies, conditions, and command ordering in the configuration; project-specific business algorithms belong only in the individual commands/scripts, never in the shared runner. Do not add application-specific dispatchers, defaults or policies to Devtool. Advanced task fields, providers, SSH and transfer adapters are optional and must not become a required integration step.
- Use only strict JSON project configuration; preserve the task field schema; document new options and keep execution plans read-only. Shell-like command strings are tokenized into argument vectors, not implicitly executed by a shell. Any configured task can be invoked directly by name; explicitly forwarded arguments after `--` apply to a single requested command. Plans, logs and examples must not contain credentials or private project configuration.
- For multi-module projects, support a single module object inside `tasks` with inline Git/Docker/local `source`, `build_commands`, `clean_commands`, `deploy_commands` and optional other operations. All downloadable source declarations belong in `tasks.NAME.source`; never add a top-level sources catalog. Use `source_dependencies` for references to other downloadable tasks and `status: "disabled"` for inactive task objects, not exclusion groups. Disabled tasks must not generate executable operations or participate in dependency expansion. Expand module/group/default selections into existing task and source contracts in `config/modules.py`; do not require per-module files, a provider, or a backend. Keep downloads, build, clean and deployment independent unless explicit task dependencies join them; source paths and command recipes remain project configuration. Source type defaults to Git; Docker sources pull explicitly tagged or digest-pinned images without starting containers. Keep special mirror preparation as explicitly configured tasks; preserve declared alternate checkout locations without moving user worktrees.
- Keep build, transfer, deployment, and service lifecycle separate unless the project explicitly defines dependencies. Never infer production targets or operate external services when testing this library.
- Preserve the optional `[transfer_history]` contract: `enabled = false`, `path = ".devtool/transfer-history.jsonl"` (project-relative or absolute), and `max_records = 1000` (positive integer). Keep disabled/default plans compatible and read-only; validation and planning must not write the journal. Enabled execution records named tasks/modules, known source/destination/image labels, outcomes and actual rsync protocol sent/received byte counts, not artifact sizes or estimates of SSH/TCP/IP traffic. Support direct rsync, native rsync/OCI and exact rsync reports forwarded by existing scripts; distinguish unavailable counters, skipped transfers and dry runs. Keep JSON Lines history separate from normal operation logs, redact secrets, retain the newest configured number of records with private atomic writes and concurrent-writer locking, and report journal errors without changing deployment exit codes.
- For delegated or scripted multi-module transfers, preserve the documented `DEVTOOL_TRANSFER` label protocol. Labels describe the next rsync invocation only; they must not define or overwrite measured counters, command execution, or operation outcomes. Keep business argument parsing in the backend.
- Follow the package boundaries in [docs/architecture.md](docs/architecture.md). Keep the runtime adapters independent of the configuration/planning/execution layers; keep artifact validation independent of delivery protocols; keep optional adapters out of ordinary local-only plans. Preserve the source-mode helper module names and packaged internal dispatch protocol. Add fast regression tests in `tests/unit/` and opt-in real-environment tests in `tests/integration/`.
- Use synthetic repositories, controlled subprocesses and mocked transports for tests. Do not edit the application repositories when changing this shared tool. Real deployments require an explicit target and project-level acceptance checks.
- Keep `templates/devtool.json` generic and copyable: valid minimal JSON containing one harmless command; document actual engine defaults and distinguish illustrative values in the reference and complete example. No actual hosts, credentials or project-specific rollout policy. Keep the template, README, configuration reference and relevant examples synchronized when the schema or CLI changes. Test the minimal file, complete example and optional blocks using read-only plans, not deployment.

## Development workflow

1. Check the repository status and locate the owning module before modifying code. Keep changes focused on the shared engine and preserve existing user changes.
2. Add or update fast tests for changed behavior, including configuration/plan compatibility where applicable. Run `./devtool test` and exercise the relevant CLI entry points or examples.
3. For template/configuration changes, test a temporary copy with `validate` and the relevant `plan` commands; the minimal JSON template is operational. For image delivery changes use `./devtool test docker`; for executable changes use `./devtool build binary` and `./devtool test binary`. Verify generic configuration/plan regressions; project-specific acceptance belongs in each project. Documentation-only edits do not require rebuilding images or contacting a remote server.
4. Update README, architecture/configuration documentation and CHANGELOG as relevant. Review `git diff --check` and the final changed files.
5. Commit and push the requested branch when authorized. Check the resulting Git status and CI results; report any verification that could not be completed.
