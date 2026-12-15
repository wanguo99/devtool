# Source architecture

The source launcher and Linux executable call `devtool_core.cli.main`. The public grammar lives in `cli/arguments.py`. Workflow routing uses one selected configuration per action.

* `config/selection.py` catalogs filenames and saves relative links. `profile.py` merges one entry with its baseline.
* `config/loader.py` returns a `model.Configuration`. BUILD entries contain typed tasks decoded by `config/tasks.py`. DEPLOY entries retain merged data for deployment-specific validation and public variable binding.
* `planning/graph.py` validates dependencies and orders build tasks. `execution/runner.py` dispatches each task once and stops on failures. `execution/component_build.py` builds local and container command lines.
* `sources/` owns Git protection and fixed image inspection. `artifacts/collect.py` copies declared outputs. `runtime/output.py` guards output paths.
* Deployment receives the parsed options, the selected configuration and an optional saved project's image directory. Only install and update require this directory.

No build ledger or implicit image dependencies are used. Project scripts own compilation, packaging and incremental cache decisions.

`planning/device.py` orders the selected services. `delivery/tar_sync.py` transfers tar deltas. `delivery/managed_target.py` publishes scoped Compose files and executes trusted remote commands. The target does not need Devtool.

## Boundaries

Only the CLI routes commands. Runtime adapters restore the host environment and provide SSH, output path and Compose operations. Configuration readers and planners perform no deployment. Build execution never loads delivery code. The source and [packaged executable](binary.md) use the same command entry point.

The controller reads the tag from each selected Docker tar. It uses one SSH destination for commands and rsync and passes only selected data to the remote host. Projects own the shell commands that load images and perform service operations. See [deployment and recovery](managed.md).
