#!/usr/bin/env bash
# Copy only the already-tested static executable and attribution, never the build tree.
set -euo pipefail
base=${RATTLEPLAYER_HOME:-$HOME/.local/share/rattleplayer}
out=$1
[[ $out == build/portable-*/RattlePlayer && -d $out/runtime/app/core ]]
exec 9>"$base/player-build.lock"
flock -s 9
LD_LIBRARY_PATH="$base/sysroot/usr/lib/x86_64-linux-gnu" \
    "$base/sysroot/usr/bin/python3" scripts/core_inputs.py verify "$base/player"
cp -L "$base/player/bazel-bin/rattleplayer" "$out/runtime/app/core/rattleplayer"
cmp "$base/player/bazel-bin/rattleplayer.unproved" "$out/runtime/app/core/rattleplayer"
notices=$PWD/$out/licenses/Rattle
mkdir -p "$notices/rattle"
cd "$base/upstream"
cp LICENSE NOTICE "$notices/"
cp rattle/NOTICE "$notices/rattle/"
shopt -s globstar nullglob
for notice in rattle/library/**/LICENSE* rattle/library/**/COPYING* rattle/library/**/NOTICE*; do
    if [[ -f $notice ]]; then cp --parents "$notice" "$notices/"; fi
done
