# Adopting Devtool in an existing project

The shared package is an orchestration layer. Preserve existing build scripts, configuration, product tests and deployment safeguards. Avoid replacing a working release path merely to move code into this library.

## 1. Wrap existing commands first

Install Devtool in an isolated environment, or use the absolute path to this checkout's `devtool`. In a project with a pre-existing local `./devtool`, **keep that entry point initially** and invoke the new command by its installed or absolute path. This avoids recursive dispatch.

With a `devtool.json` in the existing project root:

```json
{
  "commands": {
    "test": ["./devtool", "test", "all"],
    "build": ["./devtool", "build", "all"]
  },
  "tasks": {
    "check-build": {
      "dependencies": ["test", "build"]
    }
  }
}
```

Run the common tool, not the legacy repository-local launcher:

```sh
/path/to/common/devtool --project . plan build
/path/to/common/devtool --project . test
/path/to/common/devtool --project . check-build
```

For a platform-dependent old CLI, simply pass through options, for example `/path/to/common/devtool --project . build -- --platform arm64`. If the project needs defaults and validation for common flags, it can declare parameters instead. Source refresh uses download --refresh; configure update as a separate service-update action. Keep build, deployment and service operations independent unless the project explicitly joins them.

## 2. Choose task/transport boundaries

| Project style | Common Devtool owns | Existing project owns |
| --- | --- | --- |
| Multi-component IoT or embedded product | Task graph, execution, file/bundle identity, logs | Firmware toolchain, release/OTA procedures, device permissions, product contracts |
| Multi-module web/Java service | Build/test task graph, immutable candidate staging, SSH/OCI transfer | Database migration, release compatibility, traffic switch, backup and rollback |
| Native and cross-compiled C/C++ service | Parameters, build orchestration, manifest verification and rsync staging | Target architecture detection, sysroot/toolchain selection, debug stripping, offline image assembly |

Keep an explicit candidate selection and project-specific validation. Separate upload/staging from activation. Use version-specific project-managed rollout locking and rollback checks; common local history is not a substitute for production state. A general-purpose task runner cannot infer application invariants.

## 3. Move only reusable logic

Replace repeated simple command definitions with JSON. Prefer ordinary JSON and an independently maintained generator when task generation depends on project structure. Implement complex build or deployment algorithms as project scripts or libraries called by tasks. The generic orchestration core should not import business code.

After plans, local tests and appropriate target acceptance are equivalent to the legacy path, the project may switch its root launcher to the shared executable. A typical thin launcher is:

```sh
#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
exec /path/to/common/devtool --project "$root" "$@"
```

Before switching, replace any task that calls `./devtool` with the retained legacy package/script or concrete build command. Keep the original CLI/flag contracts where useful. Pin the shared tool to a tested version in the project or CI environment; update independently from product releases.

## Read-only bridge example


## Lifecycle and distribution checklist

Use the same reviewed engine source state for the executables bundled by integrating projects. Verify the architecture and matching SHA-256 sidecar before installing or replacing an existing binary; a version string alone does not identify a source revision. Keep the existing project configuration, local hidden selection and operation data intact. A project using a distinct application-specific tool requires a separate compatibility migration, not a binary drop-in.

- List/validate every supported configuration and preview its build, deployment and cleanup tasks with `plan`. Explicit `-c` does not switch the user's default profile. Track ordinary JSON recipes; ignore only the local `.devtool.json` selection and runtime state.
- Declare persistent workdir and naming prefixes together if the application uses them. Check system prerequisites; only install explicitly authorized dependencies. Do not treat preparation as permission to modify the host or deploy a service.
- Use current local source files for build recipes unless an explicit reproduction policy selects a pinned revision. Keep automatic build/candidate identity separate from instance identity.
- Make `deploy` create an intended service and `update` execute the project's explicit service-update task. Resource ownership, rollback, data preservation, tag omission and cleanup eligibility are project policies. The engine does not supply automatic container/image pruning.
- Expose safe, descriptive ordinary cleanup tasks; use a single forwarding command and project-side preview/apply and data-loss checks. A dry-run or plan must not delete resources or provision a host. Before enabling a destructive recipe, validate the actual scope and protect current, rollback, other users' and unknown resources.
- Test the affected project offline and, when authorized, exercise a disposable isolated target. Record verified release identity and acceptance boundaries in project documentation; do not silently deploy or update unrelated services as part of an engine distribution update.

The complete example declares harmless preview-only lifecycle placeholders via the existing ordinary task contract. Replace them with reviewed project scripts rather than treating the examples as a resource manager.
