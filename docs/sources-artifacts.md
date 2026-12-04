# Source groups and verified build outputs

These built-in operations are available in the same executable. They are optional; projects may continue to call their existing scripts through `[commands]`.

## Source preparation

```json
{
  "tasks": {
    "web": {
      "frontend": {
        "source": {
          "url": "https://example.invalid/frontend.git",
          "branch": "main"
        },
        "source_dependencies": [
          "library"
        ]
      },
      "library": {
        "source": {
          "url": "https://example.invalid/library.git",
          "path": "vendor/library",
          "revision": "0123456789012345678901234567890123456789",
          "submodules": true
        }
      }
    },
    "backend": {
      "source": {
        "url": "https://example.invalid/backend.git"
      },
      "source_dependencies": [
        "library"
      ]
    },
    "legacy": {
      "source": {
        "url": "https://example.invalid/legacy.git",
        "default": false
      }
    }
  }
}
```

`devtool build` executes configured commands against the current local files; neither a download declaration nor a configured Git revision implicitly triggers clone, fetch, checkout or clean-tree enforcement for build.

`devtool download` clones missing default sources. `devtool download web` selects a group, and `devtool download legacy` explicitly selects the omitted component. Each source name can be selected directly. Enclosing task objects define its groups; nested groups include all descendants. Existing repos must match their configured origin; clone skips them, download --refresh fetches origin without changing HEAD or merging. A new clone is prepared in a temporary sibling directory and published only after successful preparation. An explicitly pinned commit uses a detached checkout on the **new clone**; an existing checkout is never automatically moved to that revision. Submodule initialization is opt-in and fills only missing submodules; initialized submodule checkouts and edits are preserved. No implicit upstream remote, push, reset, or cleanup is performed. Paths must be fixed, non-overlapping project-relative locations; URLs may not embed HTTP credentials. Supply access through normal Git credential helpers or SSH configuration. Use project-specific scripts for unusual repository layouts or strict mirror remapping policies.

The default downloader type is `git`, which can also be specified explicitly. Each Git source has exactly one checkout path. Omit `path` to download into `source/<task-name>`, or set it explicitly to a project-relative directory such as `vendor/library`. Task group nesting never changes checkout paths. Symlinks and overlapping source paths are rejected; plans do not create directories or links.

For container image dependencies use the Docker downloader:

```json
{
  "tasks": {
    "images": {
      "builder": {
        "source": {
          "type": "docker",
          "url": "registry.example.invalid/team/builder:1",
          "platform": "linux/arm64",
          "default": false
        }
      }
    }
  }
}
```

The Docker type requires an explicit tag or `@sha256:<digest>` and does not accept Git-only fields. Both download and download --refresh execute `docker pull [--platform PLATFORM] IMAGE`; Docker manages image caching and authentication. No checkout path, container startup or image build is inferred. Git and Docker can share a group. Service updates are a separate configured operation. A module-oriented configuration exposes the same catalog through `download`.

The task source objects generate `download.<group>`/`download-refresh.<group>` and per-source internal tasks, which participate in ordinary task dependencies and plans. Do not define competing task names for the same groups. Git and Docker are required only for their respective source tasks, not to run Devtool itself.

## Input and artifact contracts

```json
{
  "parameters": {
    "tag": {
      "default": "candidate-001"
    }
  },
  "tasks": {
    "build": {
      "tools": ["make", "docker"],
      "requires": ["Makefile"],
      "commands": [
        "make",
        ["docker", "build", "--tag", "example.invalid/demo:{{tag}}", "."]
      ],
      "artifacts": ["dist/app"],
      "images": ["example.invalid/demo:{{tag}}"],
      "manifest": "releases/{{tag}}.json"
    },
    "deploy": {
      "verify_manifests": ["releases/{{tag}}.json"],
      "commands": [
        ["./scripts/rollout.sh", "releases/{{tag}}.json"]
      ]
    }
  }
}
```

Use `devtool build --set tag=candidate-002`, then `devtool deploy --set tag=candidate-002`. `tools` and `requires` are checked when a task begins; `--check` also reports missing local prerequisites without executing. `artifacts` are files or directories rooted in the project. `images` are explicit tagged local Docker images; identity includes image ID and OS/architecture. A configured `manifest` is emitted only after successful commands and artifact checks, and never replaces an existing manifest. `verify_manifests` checks each required file/tree and image identity before a task's commands run. The same controls can be used in dependency-only or verification-only tasks.

The manifest is an integrity record, not a signature or a replacement for the project's release compatibility or database checks. Paths and image references must match the environment that owns those outputs.

Standalone helper commands also work outside a task plan:

```sh
./devtool artifact create --output releases/demo.json --file dist/app --image example.invalid/demo:v1
./devtool artifact verify --manifest releases/demo.json
```

## Debug-symbol stripping

```sh
./devtool artifact strip --source build/runtime --destination dist/release
```

This copies a runtime directory, strips only debug sections from ELF executables and shared objects using the chosen `strip` tool, and validates that mapped load segments (excluding section-table metadata) remain identical. The input tree is not changed; the destination must not already exist. Pass a cross-toolchain executable with `--strip-command`. Use separate configured build tasks/parameters to choose debug or release artifacts and record the result with an artifact manifest. Project-specific cross compiler, sysroot and CMake/Meson settings remain in the project commands.

## Full image bundles and verified cached files

A complete offline image set can be exported and imported without Registry access:

```sh
./devtool artifact export-images --output bundles/environment.tar.gz \
  --image example.invalid/web:v1 --image example.invalid/api:v1
./devtool artifact import-images --input bundles/environment.tar.gz
```

The bundle contains the Docker-save archive and its tagged-image identity set. Import validates the directory archive, expected tags and image identities before Docker loading; an existing conflicting tag is rejected, an all-present matching bundle is reused. No containers are started. Include non-secret configuration or other artifacts in a project-defined directory bundle if a complete offline environment requires more than the image set. The real Docker 29.7.2 integration test covers both OCI incremental and two-image full-bundle save/load.

For compiler packages, firmware or other cache files with a published checksum:

```sh
./devtool artifact fetch --url https://example.invalid/toolchain/package.deb \
  --output .cache/toolchain/package.deb --sha256 <expected-64-hex-digits>
```

A matching cache file is reused. A missing or corrupted file is replaced only after a temporary download matches its specified SHA-256 and optional `--size`. A failed download leaves the existing file untouched. URLs and checksums come from project configuration; there is no automatic upstream or credential discovery.
