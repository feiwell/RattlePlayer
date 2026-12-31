#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $# != 1 || ! -f $1 ]]; then
    echo 'Usage: bash scripts/play.sh FILE (WAV, native FLAC or MPEG-1 Layer III)' >&2
    exit 2
fi
if [[ ! -x bazel-bin/rattleplayer ]]; then
    echo 'Build the Rattle binary first: bazel build //:rattleplayer' >&2
    exit 2
fi
if ! command -v pacat >/dev/null; then
    echo 'Missing pacat (Ubuntu: pulseaudio-utils)' >&2
    exit 2
fi
bazel-bin/rattleplayer --file "$1" | pacat --playback --raw --format=s16le --rate=48000 --channels=2
