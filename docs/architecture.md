# Source architecture

The source launcher and Linux executable call `devtool_core.cli.main`. The public grammar lives in `cli/arguments.py`. Help returns before project discovery. `cli/listing.py` reads the requested configurations and shares task ordering with the execution planners.

* `config/selection.py` catalogs filenames and saves relative links. `profile.py` merges one entry with its baseline.
* `config/loader.py` returns a `model.Configuration`. BUILD entries contain typed tasks decoded by `config/tasks.py`. DEPLOY entries retain merged data for deployment-specific validation and public variable binding.
* `planning/graph.py` validates dependencies and orders build tasks. `execution/runner.py` dispatches each task once and stops on failures. `execution/component_build.py` builds local and container command lines. `execution/host.py` supervises the host task group and hands off the foreground terminal.
* `sources/` owns Git protection and fixed image inspection. `artifacts/collect.py` copies declared outputs. `runtime/output.py` guards output paths.
* Install and update resolve BUILD and DEPLOY independently. Each explicit profile overrides the corresponding saved selection for that invocation. Other deployment actions read only DEPLOY. Service and package transfers use the image directory. Remote clean uses only DEPLOY.

The per-project build/.artifacts directory tracks output ownership and interrupted publications. No implicit image dependencies are used. Project scripts own compilation, packaging and incremental cache decisions.

`planning/device.py` orders the selected services and maps their required paths to file tasks. `delivery/file_sync.py` checks required files, creates bind directories, checks packages and manages relative links. `delivery/tar_sync.py` transfers tar deltas. `delivery/managed_target.py` publishes scoped Compose files and executes trusted remote commands. The target does not need Devtool.

## Boundaries

Only the CLI routes commands. Runtime adapters restore the host environment and provide SSH, output path and Compose operations. Configuration readers and planners perform no deployment. Build execution never loads delivery code. The source and [packaged executable](binary.md) use the same command entry point.

The controller reads the tag from each selected Docker tar. It uses one SSH destination for commands and rsync and passes only selected data to the remote host. Projects own the load, install, update and clean commands. `runtime/docker.py` builds the arguments for native Docker container and image actions and executes them over the same verified SSH transport. It forwards Docker output directly. See [deployment and recovery](managed.md).
