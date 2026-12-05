#!/bin/sh
set -eu

# Build the release SQLite for dynamically linked Python installations.
toolchain_home=${JEXT_TOOLCHAIN_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/jext-toolchains}
prefix="$toolchain_home/sqlite/3.51.3"
build_dir=$(mktemp -d "${TMPDIR:-/tmp}/jext-sqlite.XXXXXXXX")
trap 'rm -rf "$build_dir"' EXIT HUP INT TERM
archive="$build_dir/sqlite.tar.gz"
curl --fail --location --silent --show-error --max-time 120 \
  https://www.sqlite.org/2026/sqlite-autoconf-3510300.tar.gz -o "$archive"
printf '%s  %s\n' '81f5be397049b0cae1b167f2225af7646fc0f82e4a9b3c48c9ea3a533e21d77a' "$archive" | sha256sum -c -
tar -xzf "$archive" -C "$build_dir"
cd "$build_dir/sqlite-autoconf-3510300"
./configure --prefix="$prefix"
make
make install
printf 'SQLite installed at %s\n' "$prefix"
