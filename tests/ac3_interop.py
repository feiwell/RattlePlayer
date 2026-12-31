"""Optional AC-3/MKV interoperability checks with local synthetic signals.

    python -B tests/ac3_interop.py --reference FFMPEG --generate-only
    python -B tests/ac3_interop.py --reference FFMPEG [--host PLAYER]

FFmpeg supplies test encodings and floating-point PCM, never playback. No
sound device is opened. The two non-48 kHz cases use the WAV test suite's
independent whole-track FIR reference after decoding at the native rate.
"""
import argparse
from math import gcd
from pathlib import Path
import struct
import subprocess
import sys

import numpy as np

from check import weights

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests' / 'fixtures'
FOLDER = ROOT / 'build' / 'ac3-vectors' / 'interop'
HEADER = struct.Struct('<4sIIIIIIQQ')
STATUS = struct.Struct('<IIIHBB')
CASES = {
    'mono': (48000, 1, 192, []),
    'stereo': (48000, 2, 448, ['-channel_coupling', '0', '-stereo_rematrixing', '0']),
    'default': (48000, 2, 192, []),
    'coupled': (48000, 2, 128, ['-channel_coupling', '1', '-cpl_start_band', '0']),
    '44100': (44100, 2, 224, []),
    '32000': (32000, 2, 192, []),
    'surround': (48000, 6, 448, []),
}


def ffmpeg(exe, *args):
    return subprocess.run([exe, '-nostdin', '-v', 'error', '-n', *args],
                          stdout=subprocess.PIPE, timeout=60, check=True).stdout


def tracks(exe, output):
    # Recreate the bundled test mix in a scratch directory. The first video
    # and AAC payloads stay untouched. All extra tones are low-level probes.
    stereo = (r'0.026*sin(2*PI*440*t)*lt(mod(t\,1)\,0.18)|'
              r'0.026*sin(2*PI*660*t)*lt(mod(t\,1)\,0.18)')
    mono = r'0.026*sin(2*PI*880*t)*between(mod(t\,1)\,0.4\,0.58)'
    labels = [('und', 'Twilight'), ('zho', '原声 · 船灯'), ('eng', 'Stereo pulses'),
              ('und', 'Mono pulses'), ('zho', '简体中文'), ('eng', 'English')]
    metadata = []
    for i, (lang, label) in enumerate(labels):
        metadata += [f'-metadata:s:{i}', f'language={lang}', f'-metadata:s:{i}', f'title={label}',
                     f'-disposition:{i}', 'default' if i in (0, 1, 4) else '0']
    ffmpeg(exe, '-i', FIXTURES/'Twilight-Slices.mp4',
           '-f', 'lavfi', '-i', f'aevalsrc={stereo}:s=48000:d=8',
           '-f', 'lavfi', '-i', f'aevalsrc={mono}:s=44100:d=8',
           '-i', FIXTURES/'Twilight-MKV.srt', '-i', FIXTURES/'Twilight-English.ass',
           '-map', '0:v:0', '-map', '0:a:0', '-map', '1:a:0', '-map', '2:a:0',
           '-map', '3:s:0', '-map', '4:s:0', '-c', 'copy', '-c:a:1', 'ac3',
           '-b:a:1', '192k', '-c:a:2', 'pcm_s16le', *metadata, output)


def generate(exe):
    FOLDER.mkdir(parents=True, exist_ok=True)
    for name, (rate, channels, bitrate, options) in CASES.items():
        path = FOLDER / f'{name}.mkv'
        if path.exists():
            continue
        signal = '|'.join(f'0.06*sin(2*PI*{65 if i == 3 else 431+137*i}*t)'
                          f'+0.014*sin(2*PI*{100 if i == 3 else 9900+503*i}*t)'
                          for i in range(channels))
        # A short soundtrack tests the transition to silence and seeks into it.
        ffmpeg(exe, '-i', FIXTURES/'Twilight-Slices.mp4', '-f', 'lavfi', '-i',
               f'aevalsrc={signal}:s={rate}:d=0.45', '-map', '0:v:0', '-map', '1:a:0',
               '-c:v', 'copy', '-c:a', 'ac3', '-b:a', f'{bitrate}k', *options, path)


def read_pcm(path, host, track, rate, channels, audible):
    if host:
        command = [host, '--video', path, str(track)]
    else:
        sys.path.insert(0, str(ROOT))
        from desktop.transport import _command, _linux_path
        command = _command('video', _linux_path(path), str(track))
    frames = 8 * rate
    step = rate // 50
    quantum = rate // gcd(rate, 48000)
    # Keep at least one frame after each requested block: the core exits at EOF.
    targets = [0, 1280, 1535, audible//2+1, min(audible-step//2, frames-step-1), frames-2*step, 17]

    def seek(i):
        return b'j' + struct.pack('<I', i)

    keys = b' ' + b''.join(seek(i)+b' . ' for i in targets) + seek(0)+b' ' + b'.'*400
    result = subprocess.run(command, cwd=ROOT, input=keys, capture_output=True, timeout=90)
    if result.returncode:
        raise RuntimeError(f'{path.name}: core exit {result.returncode}, {len(result.stdout)} bytes, '
                           f'{result.stderr[-180:]!r}')
    data = result.stdout
    assert HEADER.unpack_from(data) == (b'RPV3', 480, 270, 5, rate, channels, 192, 1000000, 8000000)
    at = HEADER.size + 20*192

    def packet(position, size=0, paused=0):
        nonlocal at
        fields = STATUS.unpack_from(data, at)
        assert fields == (position, frames, rate, size, 100, paused), (path.name, fields, position)
        at += STATUS.size + size
        return data[at-size:at]

    packet(0)
    packet(0, paused=1)
    jumps = []
    for target in targets:
        pos = target // quantum * quantum
        packet(pos, paused=1)
        packet(pos)
        jumps.append((pos*48000//rate, packet(pos+step, 3840)))
        packet(pos+step, paused=1)
    packet(0, paused=1)
    packet(0)
    pcm = b''.join(packet((i+1)*step, 3840) for i in range(400))
    assert at == len(data)
    for start, block in jumps:
        assert block == pcm[start*4:start*4+3840], (path.name, 'seek mismatch', start)
    return np.frombuffer(pcm, '<i2').reshape(-1, 2).astype(float), len(jumps)


def reference(exe, path, track, rate, channels):
    # The MKV demuxer applies CodecDelay. Do not remove another 256 samples.
    raw = ffmpeg(exe, '-i', path, '-map', f'0:{track-1}', '-f', 'f32le', 'pipe:1')
    pcm = np.frombuffer(raw, '<f4').reshape(-1, channels).astype(float)*32768
    n = len(pcm)
    assert 0 < n <= 8*rate and (n+256) % 1536 == 0 and np.max(np.abs(pcm)) > 100
    if channels == 6:
        # Independent decoded planes in FL, FR, FC, LFE, SL, SR order. The
        # fixture signals cmixlev=1 and surmixlev=1; use the player's normalized
        # Lo/Ro contract, not the reference tool's own downmix policy.
        center, surround = 2**(-.75), .5
        pcm = (pcm[:, :2] + center*pcm[:, 2:3] + surround*pcm[:, 4:6]) / (1+center+surround)
    if rate == 48000:
        return n, pcm
    padded = np.pad(pcm, ((31, 0), (0, 0)), 'edge')
    padded = np.pad(padded, ((0, 64), (0, 0)))
    period = 48000 // gcd(rate, 48000)
    # Include the FIR ringing in the expected output, followed by exact zeros.
    count = ((n+31)*48000+rate-1)//rate
    out = np.empty((count, channels))
    for phase in range(period):
        first = np.arange(phase, count, period)*rate//48000
        taps = np.asarray(weights(rate, phase*rate % 48000), dtype=float)/(1 << 24)
        out[phase::period] = np.einsum('ijk,j->ik', padded[first[:, None]+np.arange(64)], taps)
    return n, out


def dither_check(exe):
    # Independent noise floor: feed identical compressed bytes repeatedly to
    # one decoder so only the PRNG phase (and initial overlap) changes. Drop
    # the 256 overlap samples of each copy before comparing with the first.
    compressed = ffmpeg(exe, '-i', FOLDER/'default.mkv', '-map', '0:a', '-c:a', 'copy',
                        '-f', 'ac3', 'pipe:1')
    raw = subprocess.run([exe, '-v', 'error', '-f', 'ac3', '-i', 'pipe:0', '-f', 'f32le', 'pipe:1'],
                         input=compressed*17, capture_output=True, check=True, timeout=60).stdout
    samples = np.frombuffer(raw, '<f4').reshape(17, -1, 2)[:, 256:].astype(float)*32768
    error = np.rint(samples[1:])-np.rint(samples[0])
    peak = np.max(np.abs(error), axis=1)
    rms = np.mean(error**2, axis=1)**.5
    print('default.mkv: FFmpeg vs itself over 16 PRNG offsets, S16 peak range',
          peak.min(axis=0), peak.max(axis=0), 'RMS range', rms.min(axis=0), rms.max(axis=0))


def compare(args, path, track, rate, channels):
    n, ref = reference(args.reference, path, track, rate, channels)
    actual, seeks = read_pcm(path, args.host, track, rate, channels, n)
    assert not np.any(actual[len(ref):]), f'{path.name}: nonzero tail'
    error = actual[:len(ref)] - np.rint(ref)
    rms = np.mean(error**2, axis=0)**.5
    peak = np.max(np.abs(error), axis=0)
    print(f'{path.name}: {n} source frames, {len(actual)} pairs, {seeks} exact seeks, '
          f'S16 peak {peak}, RMS {rms}', flush=True)
    # Zero-bit mantissa dither is implementation-dependent. FFmpeg 8.1.4
    # compared with itself at different PRNG offsets reaches peak 46, RMS
    # 1.80 on the 192 kbit/s hard transient. Keep tighter bounds for the
    # high-rate and steady cases. Do not count the padded silence in RMS.
    if path.stem in ('default', 'surround'):
        peak_limit, rms_limit = 48, 2.0
    elif path.stem in ('mono', 'stereo'):
        peak_limit, rms_limit = 2, .25
    else:
        peak_limit, rms_limit = 16, 1.0
    assert np.all(rms < rms_limit) and np.all(peak <= peak_limit), path.name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference', type=Path, required=True, help='trusted local FFmpeg executable')
    parser.add_argument('--host', type=Path, help='Rust test adapter instead of WSL')
    parser.add_argument('--generate-only', action='store_true', help='prepare local test containers only')
    parser.add_argument('--dither-check', action='store_true', help='measure reference-vs-reference dither variation')
    args = parser.parse_args()
    if args.host:
        args.host = args.host.resolve()
    generate(args.reference)
    if args.dither_check:
        dither_check(args.reference)
    if args.generate_only:
        demo = FOLDER/'Twilight-Tracks.mkv'
        if not demo.exists():
            tracks(args.reference, demo)
        print('Generated local test inputs in', FOLDER)
        return
    compare(args, FIXTURES/'Twilight-Tracks.mkv', 3, 48000, 2)
    for name, (rate, channels, _, _) in CASES.items():
        compare(args, FOLDER/f'{name}.mkv', 2, rate, channels)


if __name__ == '__main__':
    main()
