# Devtool

Run project-defined builds with Python 3.11+ and Bash. This development version uses independent BUILD and DEPLOY entries. Start with a copy of [the synthetic configuration](examples/basic/configs). Run these commands from the repository root.

```sh
./devtool --project examples/basic config set --build demo
./devtool --project examples/basic build
cat examples/basic/output/demo/target/hello/message
./devtool --project examples/basic config show
./devtool --project examples/basic distclean
./devtool --project examples/basic config clear
```

Use `clean NAME` or `distclean NAME` for one task. Unqualified `distclean` also removes build, target and image for the selected project.

Bare build, clean and distclean use the default task graph. Config, source and deploy require an action. Use `--version` to check the executable before migrating a workspace. See [configuration](docs/configuration.md) and [architecture](docs/architecture.md). Use the [deployment example](docs/configuration.md#deploy) to preview service selection. The target runs the trusted shell commands from DEPLOY with Docker Compose. Only install and update transfer image archives.

Run the focused offline regression suite from a source checkout.

```sh
PYTHONPATH=src:tests python3 -m unittest unit.test_selection unit.test_sources unit.test_module_tasks unit.test_output unit.test_workflow_cli
```

Copy [templates/configs](templates/configs) into a new workspace for a harmless example. Run `./devtool build --config example` there. In the Devtool checkout, `./devtool build binary --config devtool` invokes `scripts/build-binary.sh`. For an offline build supply a prepared local binary builder through DEVTOOL_BINARY_BUILDER. Run `./devtool build test --config devtool` for full test discovery.

Use `deploy restart [MODULE] --dry-run` to preview persistent services. Restart skips inactive containers. See the [command contract](docs/configuration.md#deploy) and [transfer and recovery guide](docs/managed.md).
