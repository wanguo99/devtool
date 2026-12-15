# Remote Compose operations

Install rsync on both hosts and OpenSSH on the controller. Configure `device.host` as `user@host` and optionally set `device.port`. Supply an Ed25519 public key in `device.host_key` or provision known_hosts on the controller. Host verification is strict. If `device.password` is set, a local Python 3 askpass helper sends it over a private one-shot socket to OpenSSH. Otherwise SSH uses noninteractive authentication. The SSH account needs access to Docker Compose with support for `up --wait`, `up --no-start`, a POSIX shell and GNU coreutils. Generated service checks require support for `healthcheck.start_interval` on both Compose and Docker Engine. They run every second during startup for up to ten seconds and every five seconds after readiness. Store a separate root and project per instance. Use a single writer during deployment.

## Transfer

Use one uncompressed docker save archive with one image and tag per image key. The engine reads its manifest without extracting files. Install and update transfer only the selected archives. The receiver compares SHA-256 with the source bytes, uses the previous tar as the rsync basis and writes compressed block deltas into a separate working file. Retry the same operation to reuse an interrupted copy. Allow space for the previous tar, partial data and the new tar. All selected changes pass SHA-256 before publication. Transport integrity does not establish package provenance.

The load command runs once per selected image key. Commands and private inputs are published separately from image archives. Generated Compose files are named `compose-MODULE.json`. The example commands manage only the named service. Existing containers must belong to the selected project, working directory and service.

If ownership differs, Devtool stops the operation. It can identify a local configuration by comparing the SSH destination, Compose project, deployment directory, service names, container names and startup commands. The comparison uses read-only Docker queries. A unique match can produce manual status, stop, clean and install commands. Check the live project and deployment window before switching. The comparison does not establish which local file originally deployed the project.

The transfer summary shows literal and matched data separately from bytes sent and received by rsync. These counters use binary units and exclude archives already verified on the target.

## Lifecycle

* Install expects absent containers. The example waits for initialization to exit successfully and for long-running services to become ready.
* Update requires existing containers. It recreates running services and uses `--no-start` for inactive services, including completed initializers. If a running service exits while its declared dependencies are being updated, the controller passes its original running state to the update command. This requires the same owned container ID and a dependency in the selected scope. Paused or transitional states require operator attention. Updating an inactive container can change its Docker status from exited to created. It stays inactive throughout.
* Start and restart omit initializers. Restart skips containers that were inactive at the start. If a running client exits after a dependency successfully restarts, its configured restart command still runs for the original container. The project command must wait for readiness before returning success. Neither command transfers files.
* Stop and clean visit services in reverse order. Stop before clean. The example retains persistent directories, volumes, networks and tar files.
* Use status and logs after a failure. Missing services are reported without blocking inspection of other services. For a partial install, stop and clean the affected module before reinstalling. For a failed update, examine the actual state before retrying. Explicitly start any service you want running if the failure left it stopped.

See [configuration](configuration.md#deploy) for command variables. The isolated integration test uses a local Docker daemon, rsync and an existing Linux image containing sh, cat and sleep.

```sh
PYTHONPATH=src python3 tests/integration/restart.py redis:7.2-alpine
```

## Shared data

Use distinct, absolute, non-overlapping paths for `deployment.root` and `deployment.data_root`. Projects may share a data root. Serialize writes across those projects. Bind the root or a subdirectory with an explicit `:ro` or `:rw` mode. The SSH user creates missing bind directories with umask 077 before Compose runs. Existing directories keep their permissions. Compose host path creation is disabled. Provide a writable parent and provision appropriate access for any service running under a different UID.

[File tasks](configuration.md#file-tasks) transfer regular files and directories with rsync `--ignore-existing`. A conflict between a file and a directory, a symlink in a mapped path or an unreadable file stops the operation. Correct the conflict and repeat the file update. Previously added files remain. The sample clean command leaves the shared data intact.
