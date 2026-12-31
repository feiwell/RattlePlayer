#!/bin/bash
set -eu
base=$(realpath "$(dirname "$0")/../sysroot")
export PATH="$base/usr/bin:/usr/bin:/bin"
export LD_LIBRARY_PATH="$base/usr/lib/x86_64-linux-gnu"
exec "$base/usr/bin/gcc" --sysroot="$base" -B"$base/usr/bin/" "$@"
