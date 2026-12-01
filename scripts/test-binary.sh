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
# Regression: independent frozen invocations through ordinary project scripts.
cat > "$scratch/nested.sh" <<'SH'
set -eu
"$1" --version
"$1" plan export
"$1" _internal transport prepare-tree --root /project --destination nested-stage
SH
mkdir "$scratch/mock-tools"
for tool in docker ssh; do
    cat > "$scratch/mock-tools/$tool" <<'SH'
#!/bin/sh
printf '%s\n' 'sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa linux/amd64'
SH
    chmod +x "$scratch/mock-tools/$tool"
done
cat > "$scratch/cached.json" <<'JSON'
{
  "transfer_history": {"enabled": true, "path": "cached-transfers/history.jsonl"},
  "commands": {"deploy.cached": ["sh", "cached.sh"]}
}
JSON
cat > "$scratch/cached.sh" <<'SH'
set -eu
export PATH="/project/mock-tools:$PATH"
printf '%s\n' 'DEVTOOL_TRANSFER {"module":"cached","image":"fixture:1","target":"example.invalid","direction":"send"}'
./devtool _internal transport oci-delta --host dev@example.invalid --workdir /srv/demo --image fixture:1 --destination cache
SH
# The host build environment normally has Python; the baseline container below
# deliberately does not. Cover a Python caller as well as a shell caller.
if command -v python3 >/dev/null; then
    (
        cd "$scratch"
        DEVTOOL_STATE_HOME="$scratch/local-state" ./devtool exec -- python3 -c '
import subprocess, sys
subprocess.run([sys.argv[1], "--version"], check=True)
subprocess.run([sys.argv[1], "_internal", "transport", "prepare-tree", "--root", sys.argv[2], "--destination", "python-stage"], check=True)
' "$scratch/devtool" "$scratch"
        test -d python-stage
        DEVTOOL_STATE_HOME="$scratch/drain-state" python3 - "$scratch/devtool" "$scratch" <<'PY'
import json, os, signal, subprocess, sys, time
from pathlib import Path
binary, root = sys.argv[1], Path(sys.argv[2])
state = Path(os.environ["DEVTOOL_STATE_HOME"])
for mode in ("pid", "group", "group-force"):
    started, completed = root / (mode + "-started"), root / (mode + "-completed")
    delay = 30 if mode == "group-force" else 2
    child = f"from pathlib import Path; import time; Path({str(started)!r}).touch(); time.sleep({delay}); Path({str(completed)!r}).touch()"
    env = {**os.environ, "DEVTOOL_STATE_HOME": str(state / mode)}
    process = subprocess.Popen([binary, "exec", "--interrupt-policy", "drain", "--", sys.executable, "-c", child],
                               cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        deadline = time.monotonic() + 10
        while not started.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(.02)
        assert started.exists()
        def interrupt():
            if mode == "pid":
                process.send_signal(signal.SIGINT)
            else:
                os.killpg(process.pid, signal.SIGINT)
        interrupt()
        if mode == "group-force":
            # A deliberate second interrupt, after the first request registered.
            time.sleep(.5)
            assert process.poll() is None
            interrupt()
        out, err = process.communicate(timeout=10)
        assert process.returncode == 130, (mode, process.returncode, out, err)
        assert completed.exists() == (mode != "group-force"), (mode, err)
        records = list((state / mode).glob("*/operations/*/operation.json"))
        assert len(records) == 1
        record = json.loads(records[0].read_text())
        expected = "unknown" if mode == "group-force" else "known"
        assert record["status"] == "CANCELLED" and record["interruption"]["outcome"] == expected, record
        assert record["interruption"]["forced"] == (mode == "group-force"), record
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
PY
    )
fi
docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp -e DEVTOOL_STATE_HOME=/tmp/state \
    --mount "type=bind,source=$scratch,target=/project" --workdir /project debian:bullseye-slim sh -eu -c '
    if command -v python3 >/dev/null; then echo "Test image unexpectedly contains Python" >&2; exit 1; fi
    ./devtool --version
    ./devtool exec -- sh nested.sh /project/devtool
    test -d nested-stage
    ./devtool -c cached.json deploy cached
    grep -q '"'"'"measurement":"skipped"'"'"' cached-transfers/history.jsonl
    grep -q '"'"'"module":"cached"'"'"' cached-transfers/history.jsonl
    grep -q '"'"'"total_bytes":0'"'"' cached-transfers/history.jsonl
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
    echo "No-Python executable, module tasks, script argument forwarding, transfer history, nested frozen invocations and internal helpers: PASS"
'
