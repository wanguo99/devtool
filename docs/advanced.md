# Optional execution and delivery capabilities

These features are optional. A project can use only the `[commands]` table in its `devtool.json` and never configure targets, transfers, or providers. See the [quick start](../README.md) first. Commands in this document that begin with `./devtool` assume you are in the Devtool source checkout.

## Operation records and execution controls

```json
{
  "tasks": {
    "build.app": {
      "commands": [
        ["python3", "scripts/build.py"]
      ],
      "resources": ["project", "compiler"],
      "timeout": 3600,
      "artifacts": ["dist/app"],
      "env": {
        "BUILD_MODE": "release"
      }
    },
    "deploy.app": {
      "commands": [
        ["python3", "scripts/deploy.py"]
      ],
      "secret_env": {
        "APP_TOKEN": "MY_DEPLOY_TOKEN"
      },
      "resources": ["project", "deployment"]
    }
  }
}
```

- `timeout` is an optional per-command wall-clock limit in seconds. Omit it for an unbounded build. The default interruption policy sends SIGTERM to the owned local subprocess group and waits up to three seconds before SIGKILL. Long-running operations can opt into `interrupt_policy: "drain"` and/or a longer `termination_grace_seconds`. See [interruption policy](configuration.md#interruption-policy) for cancellation, timeout and unknown external outcome semantics. Devtool does not automatically retry a deployment.
- `resources` declares locks held for the entire plan. The default is `["project"]`, scoped to the project checkout. Explicitly empty `resources = []` is useful for independent read-only tasks. Tasks using custom locks must share the relevant lock name to exclude one another.
- `artifacts` declares project-relative files or directories to verify after that task succeeds. Their SHA-256, type and size are recorded (directory identities include relative names, modes, content and links). This records observed outputs, not a promise that an unchanged artifact was newly built.
- `secret_env` maps child environment names to host environment references. Missing references stop the plan before any commands run; stored plans contain references, not resolved values. Non-secret `env`/parameters must not contain credentials. Known values are redacted from console output and stored logs, but projects should still avoid printing secrets or encoded derivatives. Child commands inherit the caller's environment.

Plans include a canonical SHA-256 digest. `devtool plan build --check` or `devtool build --check` reports current local executable/cwd availability and missing secret references without executing the plan. A dependency may legitimately generate a directory or executable later; execution checks each step when it runs.

The runner creates private per-operation records and bounded step logs under `${XDG_STATE_HOME:-$HOME/.local/state}/devtool/<project>-<checkout-id>/` (or `DEVTOOL_STATE_HOME` as an absolute base directory). These are not build outputs. Use `devtool history --limit 10` or `devtool show <operation-id>` to inspect the recorded result. A RUNNING record whose owner disappeared is presented as `INTERRUPTED_UNKNOWN`: inspect the actual target before retrying. Linux/POSIX is the initial supported execution platform; the core assumes process groups and advisory file locks.

For deployment and rsync traffic analysis, optionally enable the separate [transfer history journal](configuration.md#transfer-history). It keeps a configurable number of recent JSON Lines records containing rsync counters, task and transfer labels and outcomes. It does not turn artifact sizes into network usage or require all deployments to use a native adapter.

## Persistent remote workspace preparation

`devtool remote prepare` is a project-neutral, explicit setup operation. It can be invoked from a local automation recipe before a native SSH task or a project-owned deployment script. It does not require an existing remote workdir or remotely installed Devtool, and never starts a service, pulls images, copies application sources, or changes a remote Git checkout.

```sh
# One-time host provisioning by the remote administrator; choose a persistent filesystem.
sudo install -d -o root -g root -m 1777 /usr/local/devtool-workdir

# Local: resolve the default without touching the target.
devtool remote prepare --host operator@example.invalid --dry-run
# Local: install a matching architecture from a trusted dual-architecture distribution.
devtool remote prepare --host operator@example.invalid --distribution /path/to/release
# Alternatively create an explicitly chosen directory, without the shared-root requirement.
devtool remote prepare --host operator@example.invalid --workdir /srv/lab/demo --distribution /path/to/release
```

- The selected JSON's optional `prefixes.workdir` (default `/usr/local`) determines `<prefix>/devtool-workdir`. The shared directory must already exist; a writable shared directory must have the sticky bit. Devtool creates per-local-account directories with mode 0700, owned by the authenticated remote account. It derives `workdir-<16 hex digits>` from the local origin account, client hostname, resolved project root, SSH host and port, so repeated use stays in the same directory. Choose a different explicit workdir for separate deployments that need separate workspaces. If the local username already has a directory owned by another remote account, preparation fails; choose a different explicit location rather than changing ownership.
- Explicit `--workdir` must be an absolute non-root path; missing components are created when permitted by the remote user's existing permissions. Symlink components, unsafe writable workdirs, and workdirs not owned by the SSH user are refused. No permissions of existing project directories are changed. The default persistent path is not automatically cleaned up; the administrator must ensure the backing filesystem is durable and mounted with execution permitted.
- `--host` requires `user@hostname` or `user@IPv4`. `--port` and `--identity` follow the existing SSH adapter. Batch authentication and strict host-key checking are used; no password or private key is transmitted. The target only needs Linux SSH and ordinary shell/coreutils/flock, not Python. The local process probes Linux and `uname -m` before choosing an ELF distribution; never sends x86_64 binaries to AArch64 or vice versa.
- `--distribution DIR` is a trusted local release directory containing `linux-x86_64/devtool` and `linux-aarch64/devtool` (with respective `devtool.sha256` files). Supply the two native artifacts from the same release; the tool verifies digest and ELF architecture, not the provenance of a manually assembled release. Without this flag a frozen executable in a `linux-ARCH` directory uses its sibling release directories; a standalone frozen executable can upload itself on a matching architecture only. Source-mode execution defaults to `<local-project>/dist`. Missing or mismatched artifacts fail before creating target directories; there is no implicit public download or cross-architecture reuse.
- The receiver streams bytes to a private temporary file, verifies SHA-256 and runs only the verified executable's `--version`, then publishes it atomically under the workdir's `devtool` name. Matching existing executables are reused without resending them; replacements are allowed only for previously managed, unchanged executables. A lock and private `.devtool-bootstrap/sha256` receipt distinguish managed installs. A separate mode-0600 `.devtool-bootstrap/owner.json` receipt preserves the local origin name/key and workspace ID. Repeated preparations must match it; using a different local origin/project for the same explicit workdir is refused. Applications and data are not claimed by merely finding a matching executable. Unmanaged mismatches, symlinks and changed managed files are refused. An interrupted publication with an inconsistent receipt requires manual reconciliation. Other files are not altered.
- The command emits JSON with `workdir`, `engine`, `host`, `port`, `prefix`, `shared_root`, `architecture`, `sha256` and `status` (`planned`, `installed`, or `reused`), plus `local_user`, `local_user_key`, `workspace_id`, `user_prefixes` and `labels`. The labels (`org.devtool.local-user`, `org.devtool.local-user-key`, `org.devtool.workspace-id`) can be passed by an application to its build/activation recipes for provenance. The workspace ID is a full SHA-256 derived from the local origin/project, client hostname, SSH host/port and chosen workdir; the remote receipt ensures subsequent commands use the sender's account instead of the target login. Labels are not authorization or proof of human identity. Devtool never mutates an imported image's identity or applies labels to unrelated runtime resources. `--dry-run` makes no SSH connection and creates no local or remote files; architecture and digest remain unresolved. Subsequent project recipes can pass the returned workdir and use the uploaded `./devtool`. Other configured prefixes (e.g. `prefixes.image` and `prefixes.container`) are exported in literal and user-scoped forms to local project commands; the prepared engine reads the persisted origin even when executing on the SSH host. See [project prefixes](configuration.md#project-prefixes). Native named SSH targets use their explicit or derived workdir and do not implicitly bootstrap unless the task declares preparation. Application configuration, artifacts, dependencies, and deployment readiness remain separately managed by the project.

## Automatic deployment preparation

To make deployment self-contained, declare `prepare` in the selected task's configuration rather than require a pre-existing remote Git checkout. The operation is ordered as follows:

1. Resolve the named SSH target (including the derived workdir if omitted) and validate local declared management files.
2. Prepare the persistent workspace, verify/install the architecture-matching executable and check its origin receipt.
3. Synchronize the selected JSON and explicit regular management files via a SHA-256-checked bundle. Private managed-file state detects modifications and prevents takeover of existing Git worktrees or unrelated files. There is no recursive project-source transfer and no deletion of old files.
4. Verify explicitly declared target tools and pull missing dependency images only; verify requested platform and digest. Host package installation is not implicit. Do not declare registry dependencies on an offline target unless they have been preinstalled. The authenticated target user supplies its own registry credentials.
5. Execute existing configured artifact transfers and deployment commands only after preparation succeeds.

See the [configuration fields and example](configuration.md#automatic-deployment-preparation). Declared preparations are part of normal plan/operation records, with no network access during planning. An SSH loss remains an unknown outcome; reconcile target state before retrying. Preparation is not an application transaction: installation may have completed before a later dependency fails, but no service activation is scheduled by the preparation itself. If a crash leaves inconsistent managed files/receipts, refuse replacement rather than silently adopt them. A later explicit deployment can reuse the same verified preparation. Project scripts remain responsible for artifact selection, resource ownership, activation and application rollback.

Local `build` recipes operate on local files and never perform implicit Git source management. Explicit `download` is the only native source-clone/refresh operation; application build scripts may impose their own policies or use local source paths directly. An explicitly declared remote build task is still possible, but is unrelated to the default local workflow.

## Execution targets and staged transfer

Commands are local by default. A task may explicitly choose a named SSH target or an existing Docker container. Explicit target workdirs are absolute; omitted SSH workdir derives the persistent path. Task `cwd` is relative to that workdir. For example:

```json
{
  "parameters": {
    "host": {
      "type": "string",
      "default": "dev@example.invalid"
    }
  },
  "targets": {
    "lab": {
      "kind": "ssh",
      "host": "{{host}}",
      "workdir": "/srv/demo",
      "port": 22
    },
    "builder": {
      "kind": "docker",
      "container": "demo-builder",
      "workdir": "/app"
    }
  },
  "tasks": {
    "status.all": {
      "target": "lab",
      "commands": [
        ["docker", "compose", "ps"]
      ],
      "resources": []
    },
    "test.container": {
      "target": "builder",
      "commands": [
        ["python3", "-m", "unittest", "discover"]
      ]
    }
  }
}
```

`devtool status --set host=dev@lab.example` executes the configured remote command; `devtool plan status` makes no SSH connection. SSH uses batch authentication and known-host verification; optional `identity` selects an existing local SSH key file. Docker targets address existing containers, without pulling or creating them. Target environments accept non-secret `env` only; use the project's existing target-side credential configuration for secrets. The first version supports SSH `user@hostname` and `user@IPv4`.

Transfer tasks stage files or images before executing subsequent commands. They never activate a service by themselves:

```json
{
  "tasks": {
    "stage.files": {
      "transfers": [
        {
          "kind": "rsync",
          "target": "lab",
          "source": "dist/app",
          "destination": "staging/app"
        }
      ]
    },
    "stage.images": {
      "transfers": [
        {
          "kind": "registry",
          "target": "lab",
          "image": "registry.example.invalid/demo:1.0"
        }
      ]
    },
    "deploy.all": {
      "dependencies": ["stage.files"],
      "target": "lab",
      "commands": [
        ["./rollout.sh", "staging/app"]
      ]
    }
  }
}
```

- `rsync` requires a compatible Devtool helper on the destination (a matching binary or installed Python package; see [binary distribution](binary.md)), SSH and rsync on both ends, and a prepared target workspace (use `devtool remote prepare` explicitly when needed). It prepares a dedicated child staging directory, performs checksum-based compressed incremental copy with partial-file reuse, verifies the source did not change and verifies the entire received tree SHA-256. It does **not** delete destination files; if stale extra files remain, verification fails. Use a dedicated staging directory; never use a live data directory. Symlinks must be relative and contained in the tree; special files are rejected.
- `registry` reuses the caller's Docker authentication. It pushes the explicit tagged local image, pulls the requested reference at the SSH target, and checks image ID and platform. `remote_image` can specify a different accessible registry alias. A mismatch fails before any subsequent task command.
- Transfer steps run before the task's own commands; dependencies can prepare artifacts first. The project is responsible for remote application ownership checks, a deployment lock spanning the actual activation, database compatibility, health checks and rollback. Devtool's core lock is local to a checkout, not a distributed lock.

`--check` examines local commands and transfer prerequisites only, without contacting external hosts. The target's CLI/daemon/path prerequisites are checked when the transfer or command is actually executed.

### Offline bundles and OCI layer staging

```json
{
  "tasks": {
    "export.all": {
      "transfers": [
        {
          "kind": "archive-pack",
          "source": "dist",
          "destination": "bundles/release.tar.gz"
        }
      ]
    },
    "import.all": {
      "transfers": [
        {
          "kind": "archive-unpack",
          "source": "bundles/release.tar.gz",
          "destination": "restored"
        }
      ]
    },
    "stage.oci": {
      "transfers": [
        {
          "kind": "oci-delta",
          "target": "lab",
          "image": "registry.example.invalid/demo:1.0",
          "destination": "staging/oci"
        }
      ]
    }
  }
}
```

- `archive-pack` creates a portable, deterministic gzip/tar bundle of a directory and its SHA-256 tree manifest. `archive-unpack` validates paths, file types and links, extracts in a private temporary directory, checks the complete tree, and publishes into a new destination. Neither overwrites an existing output. The internal digest checks integrity, not publisher authenticity; use your project's trusted artifact channel. A project may put its Docker-save archives, non-secret configuration and build artifacts into such a directory to deliver an offline environment.
- `oci-delta` exports an explicitly tagged local Docker image, validates the OCI save layout and image identity, and stages the content-addressed blobs plus an inventory. It uses the same SSH/rsync transport to send only missing or changed content into a dedicated remote cache, retaining earlier blobs. The target reconstructs **only** the inventory's members, validates the hash of each copied member and refuses unexpected tags or mismatched candidate IDs. The reconstructed archive is loaded into Docker; the identity is checked again. A matching image already present skips the transfer. A conflicting tag fails instead of replacing it. No deployment or registry access is implicit.
- This adapter intentionally accepts single-image OCI-layout Docker-save archives with consistent OCI and Docker manifests; unsupported legacy or multi-platform layouts fail explicitly. Use `registry` or a project-defined full Docker-save bundle when necessary. The remote cache is dedicated to this project and grows as new blob versions arrive; there is no automatic cache deletion. Real Docker-save/load compatibility must be verified on the actual engine versions before selecting this backend for production. The standard tests use synthetic OCI fixtures, real local rsync and mocked Docker/SSH calls. The optional real-engine test below additionally verifies Docker 29.7.2 save/load; no live services are touched.

## Providers and automation

Use declarative tasks by default. A complex project can explicitly register Python task providers:

```json
{
  "schema": 1,
  "providers": ["tools/provider.py"],
  "project": {
    "name": "example"
  }
}
```

The provider defines `provide(context)` and returns tables for `tasks`, `parameters`, `targets` and/or `aliases`. The same strict schema and DAG validation apply; duplicate definitions fail. Providers are trusted executable project code, so they require explicit `--allow-providers`; they must return descriptions without performing the actual operations. A plain JSON plan does not execute project code. See [provider example](../examples/provider/devtool.json):

```sh
./devtool --project examples/provider --allow-providers plan task verify
./devtool --project examples/provider --allow-providers task verify
```

For a one-off local command, use `devtool exec -- COMMAND ARG...`. It does not require a configuration file, uses the selected project root (or the current directory when no project is present), and records the result using the same runner. `--timeout` limits the command; `--interrupt-policy drain` and `--termination-grace-seconds N` customize interruption. No shell is inferred; a shell must be explicitly requested as the command. This is a local developer tool, not a remotely accessible command service.

```sh
devtool exec --timeout 30 -- python3 --version
devtool plan exec -- python3 --version
devtool build --json
devtool list --json
devtool validate
```

`--json` on an executed task returns its operation record on stdout while forwarding command output to stderr; normal exit codes remain available to CI and scripts. Configuration/preflight failures may report an error before an operation exists. `validate` checks the configuration and dependency graph only. `history` and `show` never load providers. Existing schedulers/CI can invoke the same tasks; Devtool itself is not a background scheduler or service orchestrator. The GitHub CI workflow checks supported Python versions and packages the wheel.

For introducing the common tool without changing existing application behavior, see [integration and migration guide](integration.md). Keep each application's rollout logic, tests and credentials in that application's repository/environment.


## Optional real Docker integration test

Run `./devtool test docker` only on a development machine with Docker access and rsync. It builds two uniquely tagged `FROM scratch` images without network access, changes only the second application layer, exports them with Docker, reuses the unchanged blob via actual local rsync, reconstructs the new archive and reloads it. It verifies the Docker image identity and removes only its uniquely labelled fixture tags (normal build cache may remain). No container is run, no existing image tag is overwritten, and no Registry or SSH target is contacted. The test passed on Docker Server 29.7.2; compatibility with other engines and deployment environments must be verified separately. The default `./devtool test` remains container-free.
