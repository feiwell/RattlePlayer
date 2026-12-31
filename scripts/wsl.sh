#!/usr/bin/env bash
# Run from WSL Ubuntu. Project files stay on D:, the toolchain lives on ext4.
set -euo pipefail
# Several regression checks use Python assertions, including the host tests.
unset PYTHONOPTIMIZE
project=$(cd "$(dirname "$0")/.." && pwd -P)
base=${RATTLEPLAYER_HOME:-$HOME/.local/share/rattleplayer}
up=$base/upstream/rattle
work=$base/player
export RUSTUP_HOME=$base/rustup CARGO_HOME=$base/cargo BAZELISK_HOME=$base/bazelisk
export USE_BAZEL_VERSION=9.3.1
export PATH=$base/bin:$CARGO_HOME/bin:$base/sysroot/usr/bin:/usr/bin:/bin
export JOBS=2 CARGO_BUILD_JOBS=3
lib=$base/sysroot/usr/lib/x86_64-linux-gnu
export LD_LIBRARY_PATH=$lib:$lib/pulseaudio
if [[ ! -d $up || ! -x $base/bin/bazel ]]; then
    echo "Missing WSL toolchain under $base" >&2
    exit 2
fi
prepare() {
    # Keep source staging, Bazel, the ELF regressions and the test receipt
    # in the same critical section. Playback itself does not take this lock.
    exec 9>"$base/player-build.lock"
    flock -x 9
    mkdir -p "$work/vendor" "$work/src"
    if [[ ! -e $work/vendor/rattle ]]; then
        ln -s "$base/upstream" "$work/vendor/rattle"
    fi
    test "$(realpath "$work/vendor/rattle")" = "$(realpath "$base/upstream")"
    # Stage all src modules (including frame_cache.rs, hevc_wpp.rs, sdr_preview.rs and pcm_file.rs) and library inputs.
    python3 "$project/scripts/core_inputs.py" "${1:-prepare}" "$work" "${@:2}"
    cd "$work"
}
# WSLg's socket can exist briefly before the audio server is ready.
audio_sink() {
    local attempt
    for attempt in {1..10}; do
        if timeout 1 pactl get-default-sink 2>/dev/null; then return 0; fi
        sleep 0.3
    done
    echo 'WSLg audio server unavailable. Check the Windows audio session and retry.' >&2
    return 1
}
case ${1:-status} in
    build-status|proof-status)
        exec 9>"$base/player-build.lock"
        flock -s 9
        if [[ $1 == proof-status ]]; then
            python3 "$project/scripts/core_inputs.py" status "$work" --checked "${@:2}"
        else
            python3 "$project/scripts/core_inputs.py" status "$work" "${@:2}"
        fi
        ;;
    status)
        rustc -V
        cargo -V
        rustup target list --installed
        gcc -dumpfullversion
        python3 -V
        bazel --version
        audio_sink || true
        if [[ -x $up/build/rattle ]]; then
            echo "Compiler: $up/build/rattle"
        else
            echo 'Rattle compiler not ready yet.'
            running=no
            for pid in $(pgrep -x bootstrap.sh || true); do
                if [[ /proc/$pid/cwd -ef $up ]]; then
                    running=yes
                    echo "Active bootstrap: PID $pid"
                    break
                fi
            done
            if [[ $running == no ]]; then echo 'No active bootstrap detected; log may be stale.'; fi
            if [[ -f $base/bootstrap.log ]]; then
                awk '/^Stage [0-5]$/{stage=$0} NF{last=$0} END{print stage, last}' "$base/bootstrap.log"
                total=$(awk '/^MIR: [0-9]+ batches$/{n=$2} END{print n}' "$base/bootstrap.log")
                if [[ -n $total && ! -x $up/build/stage1/bootstrap ]]; then
                    shopt -s nullglob
                    parts=("$up"/build/stage1/bootstrap.work/src/Mir[0-9]*.antt)
                    echo "Stage 1 MIR files: ${#parts[@]}/$total (not overall progress)"
                    pieces=$(awk '/^code: [0-9]+ pieces$/{n=$2} END{print n}' "$base/bootstrap.log")
                    if [[ -n $pieces ]]; then
                        count=0
                        for item in "$up"/build/stage1/bootstrap.work/Piece[0-9]*; do
                            if [[ ${item##*/} =~ ^Piece[0-9]+$ && -s $item ]]; then ((++count)); fi
                        done
                        echo "Stage 1 code files: $count/$pieces (before final checks)"
                    fi
                fi
            fi
        fi
        ;;
    host-test)
        python3 "$project/tests/check.py"
        ;;
    bench-audio|bench-video|mp3-interop|flac-interop)
        # An executable from a previous build can otherwise outlive an edit.
        # Lock through the complete comparison to keep all rounds on one ELF.
        exec 9>"$base/player-build.lock"
        flock -s 9
        python3 "$project/scripts/core_inputs.py" verify "$work"
        core="$work/bazel-bin/rattleplayer"
        case $1 in
            bench-audio|bench-video)
                script=decode_bench
                if [[ $1 == bench-audio ]]; then script=audio_bench; fi
                python3 -B "$project/tests/$script.py" --core "$core" "${@:2}"
                ;;
            mp3-interop)
                python3 -B "$project/tests/mp3_interop.py" "$core"
                ;;
            flac-interop)
                python3 -B "$project/tests/flac_interop.py" "$core"
                python3 -B "$project/tests/flac_seek_interop.py" "$core"
                ;;
        esac
        ;;
    tools)
        prepare
        bazel --batch build --action_env=LD_LIBRARY_PATH --host_action_env=LD_LIBRARY_PATH --distdir="$base/dist-win" --noshow_progress --jobs=2 --local_resources=cpu=2 --local_resources=memory=8192 @@rattle++antt_src+antt_src//:antt
        ;;
    analyze|test|proof-test)
        target=rattleplayer
        receipt=()
        if [[ $1 == proof-test ]]; then
            target=rattleplayer.checked
            receipt=(--checked)
            echo 'Optional proof build; the performance executable stays separate.'
        else
            echo 'Rattle performance target: unproved, O3, whole program. Use trusted test inputs only.'
        fi
        args=(--distdir="$base/dist-win" --jobs=2 --local_resources=cpu=2 --local_resources=memory=8192 --noshow_progress)
        if [[ $1 == analyze ]]; then
            prepare
            args+=(--nobuild)
        else
            prepare begin "${receipt[@]}"
            if [[ ! -x $up/build/rattle ]]; then
                echo 'Rattle bootstrap is not complete.' >&2
                exit 2
            fi
        fi
        bazel --batch build --action_env=LD_LIBRARY_PATH --host_action_env=LD_LIBRARY_PATH "${args[@]}" "//:$target"
        if [[ $1 != analyze ]]; then
            python3 "$project/scripts/core_inputs.py" test "$work" "${receipt[@]}"
        fi
        ;;
    desktop|video|probe|frames|tracks)
        [[ ( $# == 2 || ( $# == 3 && ( $1 == video || $1 == probe || $1 == frames ) ) ) && -f $2 && -x $work/bazel-bin/rattleplayer ]] || {
            echo 'Build the player first and provide a readable media file.' >&2; exit 2;
        }
        mode=$1
        if [[ $mode == desktop ]]; then mode=control; fi
        exec "$work/bazel-bin/rattleplayer" "--$mode" "${@:2}"
        ;;
    sink)
        audio_sink >/dev/null
        exec pacat --playback --raw --format=s16le --rate=48000 --channels=2 --latency-msec=60
        ;;
    play|tone|control)
        [[ -x $work/bazel-bin/rattleplayer ]] || {
            echo 'Run test first to build the player.' >&2; exit 2;
        }
        [[ ($1 == play && $# == 2) || ($1 == control && $# -ge 2) || ($1 == tone && $# == 1) ]] || {
            echo 'Usage: bash scripts/wsl.sh play FILE | control FILE [FILE ...] | tone (WAV/FLAC/MP3)' >&2; exit 2;
        }
        for path in "${@:2}"; do
            [[ -f $path && -r $path ]] || { echo 'Expected a readable WAV, FLAC or MP3 file.' >&2; exit 2; }
        done
        audio_sink >/dev/null
        sink=(pacat --playback --raw --format=s16le --rate=48000 --channels=2)
        if [[ $1 == control ]]; then sink+=(--latency-msec=60); fi
        if [[ $1 == control ]]; then
            python3 "$project/scripts/terminal.py" "$work/bazel-bin/rattleplayer" "${@:2}"
        elif [[ $1 == tone ]]; then
            python3 "$project/tests/tone.py" | "$work/bazel-bin/rattleplayer"
        else
            "$work/bazel-bin/rattleplayer" --file "$2"
        fi | "${sink[@]}"
        ;;
    *) echo 'Usage: bash scripts/wsl.sh status|build-status|proof-status|host-test|tools|analyze|test|proof-test|bench-audio|bench-video|flac-interop|mp3-interop|tone|play|control [FILE ...]' >&2; exit 2 ;;
esac
