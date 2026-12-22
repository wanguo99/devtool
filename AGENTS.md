# Devtool maintenance

Read [README](README.md), [architecture](docs/architecture.md), [configuration](docs/configuration.md) and the tests for the behavior you are changing. Inspect the active branch and local changes before editing.

## Boundaries

- Keep the engine generic. Projects own repositories, commands, packaging, Compose policy, and application configuration. Use synthetic fixtures here. Do not add application hostnames, credentials or private release data.
- Keep Python 3.11+ source execution dependency-free. The Linux executable and the source launcher use the same CLI. Pass the host environment restored by `runtime.external_environment` to external commands.
- BUILD and DEPLOY are independent. Keep config links under output. Use one task per source checkout and run trusted build commands in the task's source directory. Keep dependency ordering in planning, output copying in artifacts and build cache decisions in project commands.
- Keep raw Docker actions scoped to configured names. Use standard Compose identity for updates. Keep previews offline, stop on errors, preserve inactive services during updates and keep credentials out of argv, diagnostics and Compose files. Preserve SSH host verification and tar integrity checks.
- Keep examples and templates portable. Document changed interfaces in the relevant guides and CHANGELOG. Avoid compatibility aliases for retired formats.

## Validation

Run focused tests first. From the repository root, run the complete offline suite with `./devtool build test --build-profile devtool`. Check the sample in README when changing configuration or command dispatch. For Compose rendering run `PYTHONPATH=src python3 tests/integration/managed_compose.py`. The [local lifecycle test](docs/managed.md) uses an isolated local Docker project. Never use actual deployment targets in engine tests.

When changing packaging, follow [binary.md](docs/binary.md). Review `git diff --check`, inspect the final changes and push only when authorized.

Default to incrementing only the patch component for each release. Change the minor or major component only on explicit request.

Keep registry routing fail-closed on mixed ownership. Bind uploads, submissions and evidence to a single approved task. Never use direct execution as an error fallback.
