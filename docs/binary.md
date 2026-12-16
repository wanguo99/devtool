# Linux executable

Build from the Devtool source checkout. The packaging script uses a native Docker builder with Python 3.11 on Debian Bullseye. The resulting controller executable includes Python and requires a compatible Linux architecture and libc. Build separately on x86_64 and aarch64. Use the controller's architecture even when the controller cross-compiles for a different target.

## Build and verify

```sh
./devtool build binary --build-profile devtool
./scripts/test-binary.sh
(cd "dist/linux-$(uname -m)" && sha256sum -c devtool.sha256)
```

The default build needs Docker, Python and pip to stage pinned packaging wheels. It uses a local Docker image ID without replacing global tags. To skip image preparation and pulls, export `DEVTOOL_BINARY_BUILDER` with a trusted local image ID in the form `sha256:` followed by 64 lowercase hex digits. This mode runs PyInstaller without networking. Record the builder ID and output checksum with the release. To use an existing native Python environment containing PyInstaller, run `./scripts/build-binary.sh --native`. This uses the host's libc baseline.

The smoke test runs a disposable project from a path with spaces. It exercises built-in configuration, release and debug builds, an offline deployment preview and cleanup. The binary CI workflow also uploads each native output directory.

## Install in a project

Copy the executable to the project root as `devtool` with execute permission. Copy [the template's configs directory](../templates/configs) alongside it in an empty sample project. Run the following from that project.

```sh
./devtool --version
./devtool build --build-profile example
```

Install the external commands your project uses on the controller. This includes Bash, any project-specific scripts and tools, and Python 3 for the password-based SSH askpass helper. Remote deployments use SSH and rsync. See [target requirements](managed.md). No Devtool installation is required on the target.
