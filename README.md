# Devtool

Version 0.35.9 resolves a shared service from the deployment baseline and host mapping. A verified image match skips recreation. See [shared services](docs/managed.md#shared-services).

Devtool routes registered services through the configured deployment agent and supports approved uploads, verification receipts, output-relative artifact destinations and host `post_build` commands. See [migration and Docker export](docs/configuration.md#build).

Run project-defined builds with Python 3.11+ and Bash. Use independent BUILD and DEPLOY entries. Start with a copy of [the synthetic configuration](examples/basic/configs). Run these commands from the repository root.

```sh
./devtool --project examples/basic config set --build-profile demo --deploy-profile lab
./devtool help build
./devtool --project examples/basic list
./devtool --project examples/basic build
cat examples/basic/output/demo/target/hello/message
./devtool --project examples/basic deploy update defaults --dry-run
./devtool --project examples/basic config show
./devtool --project examples/basic distclean
./devtool --project examples/basic config clear
```

Choose a [build profile and deployment profile](docs/configuration.md#profiles) with `-b` and `-d`. Save defaults with `config set` or override either for one command. For example, `./devtool --project examples/basic list -b demo -d lab` lists both without saving anything.

Use `./devtool help` for the command overview and `./devtool help deploy update` for one action. Use [list](docs/configuration.md#task-discovery) to see the tasks available in a particular configuration, even before downloading sources.

Use `clean NAME` or `distclean NAME` for one task. Unqualified `distclean` also removes build, target and image for the selected project.

Bare build, clean and distclean use the default task graph. Config, source and deploy require an action. Use `--version` to check the executable before migrating a workspace. See [configuration](docs/configuration.md) and [architecture](docs/architecture.md). Use the [deployment example](docs/configuration.md#deploy) to preview service selection. The target runs the trusted shell commands from DEPLOY with Docker Compose. Service install and update transfer image archives. Use a [file task](docs/configuration.md#file-tasks) to install, update or clean packages in an instance data directory without restarting services.

Run the offline suite from a source checkout. Git and rsync enable the local repository and transfer tests.

```sh
./devtool build test --build-profile devtool
```

Copy [templates/configs](templates/configs) into a new workspace for a harmless example. Run `./devtool build --build-profile example` there. See [Linux executable distribution](docs/binary.md) for building, verifying and installing a standalone controller.

Use `deploy ps -a` to inspect containers and `deploy logs example -f -n 50` to follow one module. Use `deploy logs example -f --since-start` to follow from the latest container start. Container actions map tasks to container names over SSH. Use `deploy images` to list remote images and `deploy images example` to filter by task. Use `deploy rmi IMAGE [IMAGE ...]` with explicit Docker references or IDs. Preview the actual arguments with `--dry-run`. See the [command contract](docs/configuration.md#deploy) and [transfer and recovery guide](docs/managed.md).
