"""End-to-end WAV, FLAC or MP3 to stereo S16LE benchmark on the same Linux host.

    python3 tests/audio_bench.py --core CORE --ffmpeg FFMPEG --seconds 1 600
    python3 tests/audio_bench.py --core CORE --baseline OLD --ffmpeg FFMPEG --mp3 a.mp3 b.mp3
    python3 tests/audio_bench.py --core CORE --baseline OLD --ffmpeg FFMPEG --resample a.wav b.flac

Use an existing binary only, in a controlled environment. The reference
decoder must produce the same unattenuated channels as RattlePlayer. For
stereo WAV also time FFmpeg stream copy, which can bypass the PCM codec.
MP3 mode requires trusted 48 kHz stereo files. Compare both cores bit for
bit and check FFmpeg against the same gapless timeline before timing.
For 44.1 kHz sources the two players must still agree exactly, but the
different resampling kernels are expected to produce different PCM from
FFmpeg. Report their sample peaks without treating them as a quality score.
Each method must reproduce its own SHA-256 in an untimed final pass.
"""
import argparse
from array import array
import hashlib
from pathlib import Path
import random
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import wave
from decode_bench import CorePath, child_cpu, metrics_text, process


RATE = 48000
MP3_PEAK_LIMIT = 8  # S16 LSB, same peak tolerance as mp3_interop.py


def fixture(path, seconds, channels, correlated=False):
    # Deterministic, non-silent signed samples with independent L and R.
    # Reuse one second so the memory cost is independent of the duration.
    rng = random.Random(83429)
    pcm = rng.randbytes(RATE * channels * 2)
    if correlated:
        # A bounded random walk exercises FLAC prediction and Rice residuals.
        # White noise alone mostly exercises verbatim subframes.
        pcm = bytearray(len(pcm))
        previous = [0]*channels
        for i in range(RATE * channels):
            ch = i % channels
            previous[ch] = previous[ch]*63//64 + rng.randrange(-256, 256)
            struct.pack_into('<h', pcm, 2*i, previous[ch])
    stereo = pcm
    if channels == 1:
        stereo = bytearray(RATE * 4)
        words = memoryview(stereo).cast('H')
        words[::2] = words[1::2] = memoryview(pcm).cast('H')
    digest = hashlib.sha256()
    with wave.open(str(path), 'wb') as wav:
        wav.setparams((channels, 2, RATE, seconds * RATE, 'NONE', 'NONE'))
        for _ in range(seconds):
            wav.writeframesraw(pcm)
            digest.update(stereo)
    return digest.hexdigest()


def commands(path, channels, core, baseline, ffmpeg, *, mp3=False):
    runs = {'core': [core, '--file', path]}
    if baseline:
        runs['baseline'] = [baseline, '--file', path]
    if ffmpeg:
        args = [ffmpeg, '-nostdin', '-v', 'error']
        source = ['-i', path, '-map', '0:a:0', '-vn', '-sn', '-dn']
        expand = ['-af', 'pan=stereo|c0=c0|c1=c0'] if channels == 1 else []
        if mp3:
            # Decode a seekable file so FFmpeg honors Xing/LAME delay and
            # padding. Keep native rate/channels; a mono file must fail size.
            args.extend(['-xerror', '-f', 'mp3', '-c:a', 'mp3float'])
        else:
            expand.extend(['-ar', str(RATE), '-ac', '2'])
        sink = ['-f', 's16le', 'pipe:1']
        for label, threads in [('one', '1'), ('auto', '0')]:
            runs['ffmpeg-'+label] = [
                *args, '-threads:a', threads, *source, *expand,
                '-c:a', 'pcm_s16le', '-threads:a', '1', *sink]
        if not mp3 and channels == 2 and path.suffix == '.wav':
            runs['ffmpeg-copy'] = [*args, *source, '-c:a', 'copy', *sink]
            # Give the demuxer the same 8 x 20 ms packet budget as the
            # player's fast file path as well as measuring its defaults.
            runs['ffmpeg-copy-30k'] = [*args, '-max_size', '30720', *source, '-c:a', 'copy', *sink]
    return runs


def read_pcm(argv, size, expected=None, *, consume=None, timings=None):
    buffer = bytearray(256 * 1024)
    digest = hashlib.sha256() if expected else None
    total = 0
    if timings is not None:
        cpu = child_cpu()
    start = time.perf_counter()
    with process(argv, 120) as child:
        child.stdin.close()
        if timings is not None:
            # Measure the same 960 output samples (20 ms) from every
            # process. Keep hashing and sample comparisons out of timing.
            prefix = min(size, 960*4)
            if expected or consume or child.stdout.readinto(memoryview(buffer)[:prefix]) != prefix:
                raise ValueError(f'{argv[0]}: incomplete initial PCM')
            first = time.perf_counter()-start
            total = prefix
        while count := child.stdout.readinto(buffer):
            total += count
            if total > size:
                raise ValueError(f'{argv[0]}: extra PCM data')
            if digest:
                digest.update(memoryview(buffer)[:count])
            if consume:
                consume(memoryview(buffer)[:count])
    elapsed = time.perf_counter()-start
    if total != size:
        raise ValueError(f'{argv[0]}: {total} bytes, expected {size}')
    if digest and digest.hexdigest() != expected:
        raise ValueError(f'{argv[0]}: incorrect PCM SHA-256 {digest.hexdigest()}')
    if timings is not None:
        timings.append((first, child_cpu()-cpu))
    return elapsed


def measure(path, seconds, channels, core, baseline, ffmpeg, rounds, flac=False, correlated=False,
            metrics=False):
    expected = fixture(path, seconds, channels, correlated)
    if flac:
        compressed = path.with_suffix('.flac')
        subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-y', '-i', path,
                        '-c:a', 'flac', '-compression_level', '5', compressed],
                       check=True, timeout=120)
        path = compressed
    size = seconds * RATE * 4
    jobs = commands(path, channels, core, baseline, ffmpeg)
    print(f'{path.suffix}, {channels}ch, {seconds}s, input bytes={path.stat().st_size}, '
          f'output bytes={size}, sha256={expected}', flush=True)
    # The validation runs also warm up the input file and executables.
    for argv in jobs.values():
        read_pcm(argv, size, expected)
    time_jobs(jobs, size, rounds, dict.fromkeys(jobs, expected), metrics)


def track_frames(core, path, expected_rate=RATE):
    # Duration estimated from bit rate is unreliable for VBR. The initial
    # control packet reports the exact frame count after gapless trimming.
    header = struct.Struct('<IIIHBB')
    with process([core, '--control', path], 120) as child:
        child.stdin.write(b'q')
        child.stdin.close()
        data = child.stdout.read(header.size)
    if len(data) != header.size:
        raise ValueError(f'{path}: short control packet')
    pos, frames, rate, size, volume, flags = header.unpack(data)
    if not frames or (pos, rate, size, volume, flags) != (0, expected_rate, 0, 100, 0):
        raise ValueError(f'{path}: expected {expected_rate} Hz, got {rate} Hz, {frames} frames')
    return frames


def s16le(block):
    samples = array('h')
    samples.frombytes(block)
    if sys.byteorder != 'little':
        samples.byteswap()
    return samples


def measure_track(path, core, baseline, ffmpeg, rounds, *, resample=False, metrics=False):
    rate = 44100 if resample else RATE
    frames = track_frames(core, path, rate)
    size = ((frames*RATE+rate-1)//rate) * 4
    if resample:
        # Do not force two output channels. A mono input will fail the size check.
        start = [ffmpeg, '-nostdin', '-v', 'error', '-xerror', '-threads:a', '0',
                 '-i', path, '-map', '0:a:0', '-vn', '-sn', '-dn']
        sink = ['-ar', str(RATE), '-c:a', 'pcm_s16le', '-threads:a', '1', '-f', 's16le', 'pipe:1']
        filt = 'aresample=48000:filter_size=64:cutoff=0.92:filter_type=blackman_nuttall'
        jobs = {'core': [core, '--file', path], 'baseline': [baseline, '--file', path],
                'ffmpeg-auto': start+sink, 'ffmpeg-64': start+['-af', filt]+sink}
    else:
        jobs = commands(path, 2, core, baseline, ffmpeg, mp3=True)
    digest = hashlib.sha256()
    peaks = {}
    expected = {}
    # Keep memory bounded even on long inputs. Compare every pair of
    # samples in place: no offset search, zero padding or tail cropping.
    with tempfile.TemporaryFile() as reference:
        def save(block):
            digest.update(block)
            reference.write(block)

        def compare(block):
            nonlocal peak
            actual.update(block)
            want = reference.read(len(block))
            if len(want) != len(block) or len(block) % 4:
                raise ValueError(f'{path}: incomplete stereo PCM')
            peak = max(peak, max(abs(a-b) for a, b in zip(s16le(want), s16le(block))))

        read_pcm(jobs['core'], size, consume=save)
        read_pcm(jobs['baseline'], size, digest.hexdigest())
        expected['core'] = expected['baseline'] = digest.hexdigest()
        for name in jobs:
            if not name.startswith('ffmpeg-'):
                continue
            actual = hashlib.sha256()
            reference.seek(0)
            peak = 0
            read_pcm(jobs[name], size, consume=compare)
            if not resample and peak > MP3_PEAK_LIMIT:
                raise ValueError(f'{path}: {name} peak {peak} exceeds {MP3_PEAK_LIMIT} LSB')
            peaks[name] = peak
            expected[name] = actual.hexdigest()

    errors = ', '.join(f'{name} peak={peak} LSB' for name, peak in peaks.items())
    print(f'{path}, 2ch, rate={rate}, frames={frames}, input bytes={path.stat().st_size}, '
          f'output bytes={size}, sha256={digest.hexdigest()}, {errors}', flush=True)
    time_jobs(jobs, size, rounds, expected, metrics)


def time_jobs(jobs, size, rounds, expected, metrics):
    seconds = size / (RATE * 4)
    samples = {name: [] for name in jobs}
    timings = {name: [] for name in jobs}
    order = list(jobs)
    for i in range(rounds):
        for name in order:
            extra = {'timings': timings[name]} if metrics else {}
            samples[name].append(read_pcm(jobs[name], size, **extra))
        order = order[1:]+order[:1]
    # A second full pass catches stale output or nondeterministic changes
    # without charging one decoder for hashing or reference comparison.
    for name, argv in jobs.items():
        read_pcm(argv, size, expected[name])
    for name, values in samples.items():
        median = statistics.median(values)
        times = ','.join(f'{1000*t:.3f}' for t in values)
        print(f'  {name}: median={1000*median:.3f}ms, {size/(1<<20)/median:.1f} MiB/s, '
              f'{seconds/median:.1f}x realtime, {metrics_text(timings[name])}rounds_ms=[{times}]', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--core', required=True, type=Path, action=CorePath)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--ffmpeg')
    parser.add_argument('--flac', action='store_true', help='Encode the source to FLAC before timing')
    parser.add_argument('--correlated', action='store_true', help='Use predictable samples instead of white noise')
    existing = parser.add_mutually_exclusive_group()
    existing.add_argument('--mp3', type=Path, nargs='+', help='Benchmark existing 48 kHz stereo MP3 files')
    existing.add_argument('--resample', type=Path, nargs='+',
                          help='Benchmark existing 44.1 kHz stereo WAV, FLAC or MP3 files')
    parser.add_argument('--metrics', action='store_true', help='Measure first 20 ms of output and child CPU time')
    parser.add_argument('--rounds', type=int, default=7)
    parser.add_argument('--seconds', type=int, nargs='+')
    parser.add_argument('--channels', type=int, nargs='+', choices=(1, 2))
    args = parser.parse_args()
    if args.mp3 or args.resample:
        option = '--mp3' if args.mp3 else '--resample'
        if not args.baseline or not args.ffmpeg:
            parser.error(f'{option} requires --baseline and --ffmpeg')
        if args.flac or args.correlated or args.seconds or args.channels:
            parser.error(f'{option} cannot be combined with WAV/FLAC fixture options')
        if args.rounds < 1:
            parser.error('Use positive rounds.')
        source = 'MP3 48 kHz' if args.mp3 else '44.1 kHz (different resampling kernels)'
        print(f'{source} stereo to 48 kHz S16LE, wall time from launch through pipe EOF and exit')
        for path in args.mp3 or args.resample:
            measure_track(path.resolve(), args.core.resolve(), args.baseline.resolve(),
                          args.ffmpeg, args.rounds, resample=bool(args.resample), metrics=args.metrics)
        return
    args.seconds = args.seconds or [1, 600]
    args.channels = args.channels or [2, 1]
    if args.flac and not args.ffmpeg:
        parser.error('--flac requires --ffmpeg')
    if args.rounds < 1 or any(s < 1 or s > 3600 for s in args.seconds):
        parser.error('Use positive rounds and durations between 1 and 3600 seconds.')
    print('PCM 48 kHz 16-bit to stereo S16LE, wall time from launch through pipe EOF and exit')
    with tempfile.TemporaryDirectory(prefix='rattle-pcm-') as temp:
        for channels in args.channels:
            for seconds in args.seconds:
                measure(Path(temp)/'sample.wav', seconds, channels, args.core.resolve(),
                        args.baseline.resolve() if args.baseline else None,
                        args.ffmpeg, args.rounds, args.flac, args.correlated, args.metrics)


if __name__ == '__main__':
    main()
