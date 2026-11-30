#!/bin/sh
# Prove that the portable executable needs no Python installation on its target.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
binary="$root/dist/linux-$(uname -m)/devtool"
test -x "$binary"
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT HUP INT TERM
cp "$binary" "$scratch/devtool"
mkdir "$scratch/data"
printf 'binary fixture\n' > "$scratch/data/text"
cat > "$scratch/devtool.json" <<'JSON'
{
  "parameters": {
    "mode": {
      "default": "release"
    }
  },
  "options": {
    "debug": {
      "parameter": "mode",
      "value": "debug"
    }
  },
  "commands": {
    "inspect": [
      "sh",
      "-c",
      "printf '%s\\n' \"$1\"",
      "inspect",
      "{{mode}}"
    ],
    "status": [
      "sh",
      "-c",
      "printf 'binary works\\n'"
    ],
    "backup": [
      "sh",
      "-c",
      "printf '%s\\n' \"$1\"",
      "backup"
    ]
  },
  "tasks": {
    "export": {
      "transfers": [
        {
          "kind": "archive-pack",
          "source": "data",
          "destination": "bundle.tar.gz"
        }
      ]
    },
    "import": {
      "transfers": [
        {
          "kind": "archive-unpack",
          "source": "bundle.tar.gz",
          "destination": "restored"
        }
      ]
    },
    "fixture": {
      "source": {
        "url": "https://example.invalid/fixture.git"
      }
    }
  }
}
JSON
cat > "$scratch/scripted.json" <<'JSON'
{
  "tasks": {
    "fixture": {
      "source": {"url": "https://example.invalid/fixture.git", "branch": "main"}
    },
    "ran": {
      "build_commands": [["sh", "recipe.sh"]],
      "forward_args": true
    }
  }
}
JSON
cat > "$scratch/recipe.sh" <<'SH'
printf '%s\n' "$@" > received.txt
SH
cat > "$scratch/transfer.json" <<'JSON'
{
  "transfer_history": {
    "enabled": true,
    "path": "transfers/history.jsonl",
    "max_records": 1
  },
  "commands": {
    "deploy.fixture": [
      "sh",
      "transfer.sh"
    ]
  }
}
JSON
cat > "$scratch/transfer.sh" <<'SH'
printf '%s\n' 'DEVTOOL_TRANSFER {"module":"fixture","sources":["data/"],"direction":"send"}'
printf '%s\n' 'Number of files: 1' 'Total bytes sent: 1234' 'Total bytes received: 42' \
    'sent 1234 bytes  received 42 bytes  100.00 bytes/sec' 'total size is 1000  speedup is 0.78'
SH
cat > "$scratch/modules.json" <<'JSON'
{
  "tasks": {
    "apps": {
      "local": {
        "source": {
          "path": "data"
        },
        "build_commands": [
          [
            "sh",
            "-c",
            "printf module-build > data/build.out"
          ]
        ],
        "clean_commands": [
          [
            "rm",
            "--",
            "data/build.out"
          ]
        ],
        "deploy_commands": [
          [
            "sh",
            "-c",
            "cp data/build.out data/deployed.out"
          ]
        ]
      }
    },
    "optional": {
      "source": {
        "url": "https://example.invalid/module.git",
        "default": false
      },
      "build_commands": [
        [
          "echo",
          "not a default module"
        ]
      ]
    },
    "builder": {
      "source": {
        "type": "docker",
        "url": "registry.example.invalid/builder:1",
        "platform": "linux/arm64",
        "default": false
      }
    },
    "retired": {
      "status": "disabled",
      "source": {
        "url": "https://example.invalid/retired.git"
      },
      "build_commands": [
        [
          "false"
        ]
      ]
    },
    "recipe": {
      "default": false,
      "forward_args": true,
      "build_commands": [
        [
          "sh",
          "recipe.sh",
          "build"
        ]
      ]
    }
  }
}
JSON
mkdir -p "$scratch/profile-demo/configs"
cat > "$scratch/profile-demo/configs/a.json" <<'JSON'
{"commands":{"test":["sh","-c","printf a > selected"]}}
JSON
cat > "$scratch/profile-demo/configs/b.json" <<'JSON'
{"commands":{"test":["sh","-c","printf b > selected"]}}
JSON
ln -s configs/a.json "$scratch/profile-demo/devtool.json"
docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp -e DEVTOOL_STATE_HOME=/tmp/state \
    --mount "type=bind,source=$scratch,target=/project" --workdir /project debian:bullseye-slim sh -eu -c '
    if command -v python3 >/dev/null; then echo "Test image unexpectedly contains Python" >&2; exit 1; fi
    ./devtool --version
    ./devtool status
    ./devtool inspect --debug
    ./devtool plan download >/tmp/source-plan.json
    ./devtool plan download --refresh >/tmp/source-refresh-plan.json
    ./devtool _internal sources --help >/tmp/source-help.txt
    ./devtool _internal transport --help >/tmp/transport-help.txt
    ./devtool _internal manifest --help >/tmp/artifact-help.txt
    ./devtool _internal transport prepare-tree --root /project --destination stage
    test -d stage
    ./devtool plan export >/tmp/plan.json
    ./devtool backup -- --fixture-argument
    ./devtool export
    ./devtool import
    cmp data/text restored/text
    ./devtool artifact create --output candidate.json --file restored
    ./devtool artifact verify --manifest candidate.json
    digest=$(sha256sum data/text | cut -d " " -f 1)
    ./devtool artifact fetch --url file:///project/data/text --output cached.txt --sha256 "$digest"
    cmp data/text cached.txt
    ./devtool history --limit 1 >/tmp/history.json
    ./devtool -c scripted.json validate >/tmp/scripted-config.json
    ./devtool -c scripted.json plan download fixture >/tmp/scripted-plan.json
    test ! -e received.txt
    ./devtool -c scripted.json build ran --platform arm64 --jobs 8 --path "with spaces"
    printf "%s\n" --platform arm64 --jobs 8 --path "with spaces" > expected.txt
    cmp received.txt expected.txt
    ./devtool -c transfer.json validate >/tmp/transfer-config.json
    ./devtool -c transfer.json plan deploy fixture >/tmp/transfer-plan.json
    test ! -e transfers
    ./devtool -c transfer.json deploy fixture
    ./devtool -c transfer.json deploy fixture
    test "$(wc -l < transfers/history.jsonl)" -eq 1
    grep -q '"'"'"task":"deploy.fixture"'"'"' transfers/history.jsonl
    grep -q '"'"'"module":"fixture"'"'"' transfers/history.jsonl
    grep -q '"'"'"sent_bytes":1234'"'"' transfers/history.jsonl
    grep -q '"'"'"received_bytes":42'"'"' transfers/history.jsonl
    grep -q '"'"'"total_bytes":1276'"'"' transfers/history.jsonl
    ./devtool -c modules.json validate >/tmp/modules-config.json
    grep -q "disabled_tasks" /tmp/modules-config.json
    if ./devtool -c modules.json plan download retired; then exit 1; fi
    if ./devtool -c modules.json plan build retired; then exit 1; fi
    ./devtool -c modules.json plan download optional >/tmp/module-download.json
    ./devtool -c modules.json plan download builder >/tmp/image-download.json
    grep -q "registry.example.invalid/builder:1" /tmp/image-download.json
    grep -q "linux/arm64" /tmp/image-download.json
    ./devtool -c modules.json build recipe --platform arm64
    printf "%s\n" build --platform arm64 > expected.txt
    cmp received.txt expected.txt
    ./devtool -c modules.json plan build apps >/tmp/module-build.json
    test ! -e source/optional
    test ! -e data/build.out
    ./devtool -c modules.json build
    test "$(cat data/build.out)" = module-build
    ./devtool -c modules.json deploy local
    cmp data/build.out data/deployed.out
    ./devtool -c modules.json clean local
    test ! -e data/build.out
    test -e data/deployed.out
    ./devtool --project profile-demo test
    test "$(cat profile-demo/selected)" = a
    ./devtool --project profile-demo -c configs/b.json test
    test "$(cat profile-demo/selected)" = b
    ./devtool --project profile-demo config configs/b.json
    test "$(readlink profile-demo/devtool.json)" = configs/b.json
    ./devtool --project profile-demo -c configs/a.json test
    test "$(cat profile-demo/selected)" = a
    test "$(readlink profile-demo/devtool.json)" = configs/b.json
    ./devtool --project profile-demo test
    test "$(cat profile-demo/selected)" = b
    test ! -e profile-demo/configs/selected
    echo "No-Python executable, module tasks, script argument forwarding, transfer history and internal archive helper: PASS"
'
