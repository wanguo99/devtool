# Remote Compose operations

Install rsync on both hosts and OpenSSH on the controller. Configure `device.host` as `user@host` and optionally set `device.port`. Supply an Ed25519 public key in `device.host_key` or provision known_hosts on the controller. Host verification is strict. If `device.password` is set, a local Python 3 askpass helper sends it over a private one-shot socket to OpenSSH. Otherwise SSH uses noninteractive authentication. The SSH account needs access to Docker Compose with support for `up --wait`, `up --no-start`, a POSIX shell and GNU coreutils. Generated service checks require support for `healthcheck.start_interval` on both Compose and Docker Engine. They run every second during startup for up to ten seconds and every five seconds after readiness. Store a separate root and project per instance. Use a single writer during deployment.

## Transfer

Use `image/docker/KEY.tar` for each local archive. Keep the remote path `image/KEY.tar` for incremental transfers. Use one uncompressed docker save archive with one image and tag per image key. The engine reads its manifest without extracting files. Install and update transfer only the selected archives. The receiver compares SHA-256 with the source bytes, uses the previous tar as the rsync basis and writes compressed block deltas into a separate working file. Retry the same operation to reuse an interrupted copy. Allow space for the previous tar, partial data and the new tar. All selected changes pass SHA-256 before publication. Transport integrity does not establish package provenance.

The load command runs once per selected image key. Commands and private inputs are published separately from image archives. Generated Compose files are named `compose-MODULE.json`. The example commands manage only the named service. Existing containers must belong to the selected project, working directory and service.

If ownership differs, Devtool stops the install or update. It can identify a local configuration by comparing the SSH destination, Compose project, deployment directory, service names, container names and startup commands. The comparison uses read-only Docker queries. A unique match can produce manual ps, stop, rm and install commands. Check the live project and deployment window before switching. The comparison does not establish which local file originally deployed the project.

The transfer summary shows literal and matched data separately from bytes sent and received by rsync. These counters use binary units and exclude archives already verified on the target.

Progress reports processed archive bytes, including matched blocks. A verified tar may still need loading, and an existing image may still be used to recreate containers. The optional stdout result of a successful load command is a single line containing `loaded` or `reused`. Other successful commands get a neutral completion message. Service timings include any wait performed by the project command. Container IDs and Docker states distinguish recreation from reuse. A recreated inactive initializer has not run.

File counts compare regular file contents before and after the action. Identical contents count as retained, even if extracted again. Link counts refer to the configured relative targets. Changes to standalone file packages do not restart services.

## Lifecycle

* Install expects absent containers. The example waits for initialization to exit successfully and for long-running services to become ready.
* Update requires existing containers. It recreates running services and uses `--no-start` for inactive services, including completed initializers. If a running service exits while its declared dependencies are being updated, the controller passes its original running state to the update command. This requires the same owned container ID and a dependency in the selected scope. Paused or transitional states require operator attention. Updating an inactive container can change its Docker status from exited to created. It stays inactive throughout.
* For a failed update, examine the actual state before retrying. For a partial install, check the selected names, stop and remove affected containers, then reinstall that module.

## Docker over SSH

Omitting the module selects all configured containers, including initializers. Check `--dry-run` before changing services. No BUILD or image transfer is needed for these commands.

* Ordinary `start` and `stop` use the installed `compose-MODULE.json` on the target. Compose handles dependencies within each module. Modules start in dependency order with `docker compose start --wait --wait-timeout 120` and stop in reverse order with `docker compose stop`. A nonzero exit stops the sequence. The timeout for shutdown is set separately with `-t`.
* Whole-project `restart` runs that stop sequence followed by start. Named restart, explicit Docker signals, start with Docker attach options, ps, logs and rm use Docker directly by container name without Compose readiness checks.

* `ps` uses exact container name filters. Add `-a` to include inactive containers.
* `logs` streams the retained log as supplied by Docker. Use `-n 50` for the last 50 lines or `--follow --tail 0` for new lines only. Use `--since-start` instead of `--since VALUE` to read from each container’s most recent start. The target inspects the container ID and start time together before reading logs by ID. Stopped containers use their last start. Containers that never started are skipped with a diagnostic. Missing containers fail the command. Each container has its own stream. Follow mode runs them concurrently until interrupted. Output has no added prefixes or redaction and may contain secrets.
* `start` and `restart` can run completed initializers. Restart can also start stopped containers. Neither applies changed deployment settings.
* `start -ai` requests an SSH terminal when input comes from a terminal. For containers created with interactive TTY support, press Ctrl+P then Ctrl+Q to detach, or specify a sequence with `--detach-keys ctrl-x,ctrl-y`. Piped input and attach-only commands keep the non-PTY transport.
* `stop` and `rm` take Docker options. The legacy link removal option is unavailable because tasks address containers by name. Removal normally requires stopped containers. Force and volume flags have their native destructive effects.

## Remote images

Use `deploy images` for the remote Docker image list. Add `-a` for intermediate images or `--digests` for digests. No build selection or running container is required. Docker lists images loaded into its store, excluding tar files on disk.

* `deploy images example` resolves the task's distinct image keys and optional [repository prefix](configuration.md#deploy). Multiple repositories use repeated reference filters. Use `images all` to select the configured service tasks.
* `deploy images team/demo:release` forwards a repository or tagged reference when it does not match a task. Raw filters and output formats are also supported.
* `deploy rmi IMAGE [IMAGE ...]` takes literal references or IDs, never a task expansion. Docker treats an untagged repository name as its latest tag. Check the target with `--dry-run`. Force removal requires explicitly passing `-f`. The command does not stop containers or delete tar archives.

## Manual deployment

A manually built single-tag `docker image save` archive named `KEY.tar` can be used in the selected `image/docker/` directory. Use a fresh tag for changed content if the load command skips existing tags. The target can load it with `docker image load -i KEY.tar`. For a module already deployed, run `docker compose -f compose-MODULE.json up -d --no-deps SERVICE` from the project directory after checking the referenced image and inputs.

To use `deploy update` after independent Compose deployment, match the project, working directory, service and container names. Native Compose labels identify the instance. Update replaces the module file with the configured definition. Containers created with `docker run` can use the six Docker actions directly, but require recreation through Compose for managed updates.

See [configuration](configuration.md#deploy) for command variables. The isolated integration test uses a local Docker daemon, rsync and an existing Linux image containing sh, cat and sleep.

```sh
PYTHONPATH=src python3 tests/integration/restart.py redis:7.2-alpine
```

## Instance data

Use distinct, absolute, non-overlapping paths for `deployment.root` and `deployment.data_root`. Use an independent data root per instance. Bind the root or a subdirectory with an explicit `:ro` or `:rw` mode. The SSH user creates missing bind directories with umask 077 before Compose runs. Existing directories keep their permissions. Compose host path creation is disabled. Provide a writable parent and provision appropriate access for any service running under a different UID.

[File tasks](configuration.md#file-tasks) transfer gzip tar archives and execute explicit project commands. Correct conflicting directories or links before retrying. Removing a container leaves bind-mounted files intact. The example skips package tasks during service update and cleanup. Review individual package commands before explicit updates or cleanup.

## Shared services

Set `shared = "helper"` in the business deployment table. The baseline
defines an independent project and maps SSH hosts to variants. For example,
a shared module with its own container user can use these baseline tables.

```toml
[shared.helper.hosts]
"user@example.invalid" = "small"

[shared.helper.base.deployment]
project = "helper"
root = "/var/tmp/helper"
runtime_profile = "helper"
ensure_image = true

[shared.helper.base.tasks.all]
dependencies = ["helper"]

[shared.helper.base.tasks.helper.services.worker]
image = "worker"
command = "exec worker"

[shared.helper.base.tasks.helper.services.worker.container]
container_name = "sample-worker"
network_mode = "none"

[shared.helper.variants.small.tasks.helper.services.worker.container]
user = "123:456"
```

The business profile supplies the SSH connection, architecture, agent policy,
commands, image prefix and verified export setting. Enable `verify_exports`.
Unknown hosts and overlapping definitions are rejected. Keep the project
and directories separate from the business deployment.

Whole-project install and update check this helper first. Use install or
update with the helper module name to check only that service. An absent
container is installed. A matching container image ID returns success without
restarting even a stopped container. A different ID selects update and
preserves the prior running state. The check uses verified export metadata,
not a floating tag or a health probe. The shared module supports install, update, start, ps, logs and images. A change to mounts or commands alone does
not trigger a rebuild.

Other module operations and cleanup never cascade. A managed change needs its
own agent request and approval. Approved requests keep their original scope
and receipt handling. Dry runs describe the additional check under
`ensure_image` without making a remote decision.

An optional absolute `deployment.agent_observer` can answer service and services
queries when the protected enrollment check confirms a never-enrolled host.
It cannot authorize deployment, accept writes or replace a failed agent.
For registered projects, a file-only task requires an exact match of the full
project with every service UNMANAGED, checked again before delivery.


When a shared service needs installation or replacement, the controller checks
local driver bind directories over the existing SSH connection. A whole install
can run a selected file task early if it provides the missing directory under
the business data root. Other missing directories stop the operation. Updates
and explicit helper commands never install business files. Explicit start
checks container ownership and the shared bind directories before starting.
