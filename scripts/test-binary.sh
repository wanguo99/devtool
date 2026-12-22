#!/bin/sh
# Exercise the packaged CLI under a path containing spaces, without a daemon.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
binary="$root/dist/linux-$(uname -m)/devtool"
test -x "$binary"
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT HUP INT TERM
mkdir "$scratch/isolated sample"
cd "$scratch/isolated sample"
cp -R "$root/examples/basic/configs" .
"$binary" list -b demo -d lab | grep -q "^hello "
"$binary" config set --build-profile demo --deploy-profile lab
"$binary" help deploy update | grep -q -- "--dry-run"
"$binary" list build | grep -q "^hello "
"$binary" list deploy | grep -q "^defaults .*install update clean$"
"$binary" build
test "$(cat output/demo/target/hello/message)" = release
sed -i 's/BUILD_PROFILE = "release"/BUILD_PROFILE = "debug"/' configs/build/demo.toml
"$binary" build hello
test "$(cat output/demo/target/hello/message)" = debug
"$binary" deploy ps example -a --dry-run | grep -q 'offline-plan'
"$binary" deploy update defaults -b demo -d lab --dry-run | grep -q "output/demo/image"
"$binary" deploy logs example -f -n 0 --dry-run | grep -q 'sample-demo'
"$binary" deploy logs --since-start -f example --dry-run | grep -q State.StartedAt
"$binary" deploy images example -q --dry-run | grep -q '"images", "-q", "demo"'
"$binary" deploy rmi demo:1 demo:2 --dry-run | grep -q '"rmi", "demo:1", "demo:2"'
"$binary" distclean
test ! -e output/demo/build
test ! -e output/demo/target
"$binary" config clear
test ! -L output/build.toml
test ! -L output/deploy.toml
