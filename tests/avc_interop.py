"""Optional independent comparison, not a playback dependency. Never opens an audio device."""
from pathlib import Path
import argparse
import struct
import subprocess
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop.video import Info, HEADER, ENTRY
from desktop.transport import _command, _linux_path


def invoke(path, mode, payload, host=None):
    cmd = ([str(host), '--'+mode, str(path)] if host else _command(mode, _linux_path(path)))
    result = subprocess.run(cmd, input=payload, capture_output=True, timeout=90, cwd=ROOT)
    if result.returncode:
        raise RuntimeError(f'{mode}: rc={result.returncode}, output bytes={len(result.stdout)}, {result.stderr[-180:]!r}')
    return result.stdout


def compare(path, raw, pcm, host=None, pns=False):
    info = Info.parse(invoke(path, 'probe', b'', host))
    print(path.name, info, flush=True)
    assert info.codec == 5 and info.aac and info.rate == 48000
    length = info.width * info.height * 3 // 2
    assert len(raw) == info.count * length
    order = [*range(info.count), info.count//2, 0, info.count-1, 1, 1, info.count//3]
    start = time.monotonic()
    response = invoke(path, 'frames', struct.pack(f'<{len(order)}I', *order), host)
    elapsed = time.monotonic() - start
    assert len(response) == len(order) * (8+length)
    for i, index in enumerate(order):
        offset = i * (length+8)
        assert struct.unpack_from('<II', response, offset) == (index, length)
        expected = raw[index*length:(index+1)*length]
        actual = response[offset+8:offset+8+length]
        if actual != expected:
            diff = np.frombuffer(actual,'u1').astype(int) - np.frombuffer(expected,'u1')
            raise AssertionError(f'frame {index}: {np.count_nonzero(diff)} differences, first {np.flatnonzero(diff)[:12]}, max {np.max(abs(diff))}')
    print(f'{info.count} frames and 6 seeks: I420 byte-exact ({elapsed:.3f}s incl. startup and transfer)')
    keys = bytearray(b' ')
    targets = [0, info.frames//2+7, 1473, info.frames-1301, 0]
    for t in targets:
        keys += b'j' + struct.pack('<I', t) + b' . '
    keys += b'j' + bytes(4) + b' ' + b'.' * ((info.frames+959)//960)
    data = invoke(path, 'video', keys, host)
    assert Info.parse(data[:HEADER.size]) == info
    at = HEADER.size + info.count*ENTRY.size
    def packet(want, paused, size):
        nonlocal at
        fields = struct.unpack_from('<IIIHBB', data, at)
        assert fields == (want, info.frames, info.rate, size, 100, int(paused)), fields
        at += 16 + size
        return data[at-size:at]
    packet(0, False, 0)
    packet(0, True, 0)
    slices = []
    for t in targets:
        packet(t, True, 0)
        packet(t, False, 0)
        slices.append(packet(t+960, False, 3840))
        packet(t+960, True, 0)
    packet(0, True, 0)
    packet(0, False, 0)
    output = b''.join(packet(min(i+960, info.frames), False, min(info.frames-i, 960)*4)
                      for i in range(0, info.frames, 960))
    assert at == len(data)
    for t, part in zip(targets, slices):
        assert output[4*t:4*(t+960)] == part, f'AAC random seek at {t}'
    samples = np.frombuffer(output, '<i2').reshape(-1, 2).astype(int)
    reference = np.frombuffer(pcm, '<i2').reshape(-1, info.channels)[:info.frames]
    assert len(reference) == info.frames and np.max(abs(samples)) > 100
    error = abs(samples - reference)
    print(f'{len(samples)} stereo pairs + 5 seeks: max error {error.max()}, RMS {np.mean(error**2)**.5:.4f} S16')
    if pns:
        # Perceptual noise substitution does not specify the waveform phase.
        ref = reference.astype(float)
        rms = np.sqrt(np.mean(samples**2, axis=0) / np.mean(ref**2, axis=0))
        print('AAC noise substitution: per-channel RMS ratios', rms)
        assert np.max(np.abs(rms-1)) < .01
    else:
        assert error.max() <= 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('movie', type=Path)
    parser.add_argument('--reference', type=Path, help='independent ffmpeg test executable')
    parser.add_argument('--host', type=Path, help='optional Rust executable instead of the WSL build')
    parser.add_argument('--pns', action='store_true', help='compare energy, not phase, for PNS noise')
    args = parser.parse_args()
    movie = args.movie.resolve()
    if args.reference:
        def extract(*options):
            return subprocess.run([str(args.reference), '-v', 'error', '-i', str(movie), *options, 'pipe:1'],
                                  stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=60).stdout
        raw = extract('-an', '-pix_fmt', 'yuv420p', '-f', 'rawvideo')
        pcm = extract('-vn', '-f', 's16le')
    else:
        raw = movie.with_suffix('.yuv').read_bytes()
        pcm = movie.with_suffix('.s16').read_bytes()
    compare(movie, raw, pcm, args.host, args.pns)


if __name__ == '__main__':
    main()
