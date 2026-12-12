#!/bin/sh
# Native-architecture, glibc-baseline self-contained Linux executable.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
case "$(uname -m)" in
    x86_64|aarch64) arch=$(uname -m) ;;
    *) echo 'Unsupported binary architecture' >&2; exit 2 ;;
esac
output="$root/dist/linux-$arch"
mkdir -p "$output"
if [ "$#" -eq 1 ] && [ "$1" = "--native" ]; then
    # The caller provides PyInstaller in the selected build Python environment.
    PYTHONHASHSEED=0 PYTHONPATH="$root/src${PYTHONPATH:+:$PYTHONPATH}" python3 -m PyInstaller --noconfirm --clean --onefile --noupx \
        --name devtool --paths "$root/src" --add-data "$root/src/devtool_core/delivery/managed_target.py:devtool_core/delivery" --collect-submodules devtool_core \
        --distpath "$output" --workpath "$root/build/pyinstaller-$arch" --specpath "$root/build" "$root/packaging/entry.py"
elif [ "$#" -eq 0 ]; then
    builder="${DEVTOOL_BINARY_BUILDER:-}"
    if [ -z "$builder" ]; then
        context="$root/.cache/binary-builder-$arch"
        mkdir -p "$context/wheels"
        cp "$root/packaging/Dockerfile" "$root/packaging/requirements.txt" "$context/"
        download_wheels() {
            python3 -m pip download --only-binary=:all: --python-version 311 \
                --implementation cp --abi cp311 --platform "manylinux2014_$arch" \
                --dest "$context/wheels" -r "$context/requirements.txt" "$@"
        }
        if ! download_wheels --no-index --find-links "$context/wheels"; then
            download_wheels
        fi
        # Use this build's image ID. Never replace another checkout's builder tag.
        builder=$(docker build --quiet --network none --provenance=false "$context")
    fi
    if [ "${#builder}" -ne 71 ] || ! printf '%s\n' "$builder" | grep -Eq '^sha256:[0-9a-f]{64}$'; then
        echo 'Expected an immutable local binary builder ID (sha256 and 64 hex digits)' >&2
        exit 2
    fi
    printf 'Binary builder: %s\n' "$builder"
    docker run --rm --pull=never --network none --user "$(id -u):$(id -g)" \
        -e PYTHONHASHSEED=0 -e HOME=/tmp -e PYTHONPATH=/src/src -e PYINSTALLER_CONFIG_DIR=/tmp/pyinstaller \
        --mount "type=bind,source=$root,target=/src,readonly" \
        --mount "type=bind,source=$output,target=/out" \
        "$builder" python -m PyInstaller --noconfirm --clean --onefile --noupx \
        --name devtool --paths /src/src --add-data "/src/src/devtool_core/delivery/managed_target.py:devtool_core/delivery" --collect-submodules devtool_core \
        --distpath /out --workpath /tmp/work --specpath /tmp /src/packaging/entry.py
else
    echo 'Usage: build-binary.sh [--native]' >&2; exit 2
fi
(cd "$output" && sha256sum devtool > devtool.sha256)
"$output/devtool" --version
printf 'Binary: %s\n' "$output/devtool"
