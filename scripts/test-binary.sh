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
"$binary" config set --build demo --deploy lab
"$binary" build compile
test "$(cat output/demo/target/hello/message)" = release
"$binary" build compile hello --debug
test "$(cat output/demo/target/hello/message)" = debug
"$binary" deploy status example --dry-run | grep -q 'offline-plan'
"$binary" build distclean
test ! -e output/demo/build
test ! -e output/demo/target
"$binary" config clear
test ! -L output/build.toml
test ! -L output/deploy.toml
