"""Optional full-resolution 10-bit comparisons. Hold one pair of frames at a time.

python -B tests/hevc10_stream.py --reference FFMPEG build/ten-more/1080p.mkv
"""
import argparse
from hashlib import sha256
from pathlib import Path
import struct
import subprocess
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop.color import Color, image
from desktop.transport import _command, _launch, _linux_path
from desktop.video import _read_payload


def compare(path, reference, host, *, order=None, look_ahead=False, preview=False):
    def command(mode):
        if host:
            return [host, '--'+mode, path]
        return _command(mode, _linux_path(path))

    probe = subprocess.run(command('probe'), cwd=ROOT, capture_output=True, check=True, timeout=30)
    _, w, h, codec, _, _, count, _, _ = struct.unpack('<4sIIIIIIQQ', probe.stdout)
    assert codec == 7 and 0 < w <= 4096 and 0 < h <= 2160 and 0 < count <= 500000
    size = w*h*3
    # Use the fine container clock for the raw encoder too. A millisecond
    # Matroska PTS can otherwise be truncated to the previous 1/24-second tick.
    oracle = [reference, '-v', 'error', '-nostdin', '-i', path, '-map', '0:v:0', '-an',
              '-fps_mode', 'passthrough', '-enc_time_base', 'demux',
              '-pix_fmt', 'yuv420p10le', '-f', 'rawvideo', 'pipe:1']
    # Retain only digests for seeks around a POC wrap and the final GOP.
    if order is None:
        order = (count-1, 0, 256, 255, 257, 300, 299, 49, 47, 48, 1, count-2)
    targets = [i for i in order if 0 <= i < count]
    samples = {}
    previews = []
    low = 0
    with (subprocess.Popen(oracle, stdout=subprocess.PIPE) as ref,
          _launch(command('frames'), 'frames', cwd=ROOT, stdin=subprocess.PIPE,
                  stderr=subprocess.DEVNULL) as proc):
        def frame(index):
            request = index | (1 << 30) if look_ahead else index
            proc.stdin.write(struct.pack('<I', request))
            proc.stdin.flush()
            if proc.stdout.read(8) != struct.pack('<II', request, size):
                raise AssertionError((path.name, 'frame header', index))
            data = proc.stdout.read(size)
            assert len(data) == size
            return data

        try:
            if preview:
                tags = Color(*_read_payload(proc, 0xfffffffa, 36)[:4])
                if tags.primaries == 9 or tags.transfer in (16, 18):
                    raise ValueError(f'{path.name}: HDR or wide gamut requires desktop conversion')
            for i in range(count):
                data = frame(i)
                expected = ref.stdout.read(size)
                assert len(expected) == size, (path.name, 'truncated reference', i)
                values = np.frombuffer(data, '<u2')
                if data != expected:
                    correct = np.frombuffer(expected, '<u2')
                    diff = np.flatnonzero(values != correct)
                    k = int(diff[0])
                    plane = 0 if k < w*h else 1+(k-w*h)//(w*h//4)
                    start = 0 if not plane else w*h+(plane-1)*(w*h//4)
                    row, col = divmod(k-start, w if not plane else w//2)
                    raise AssertionError((path.name, i, 'YUV'[plane], col, row,
                                          int(values[k]), int(correct[k]), len(diff)))
                if preview:
                    rgb = image(expected, w, h, 10, tags)
                    reference_lines = np.asarray(rgb).transpose(0, 2, 1).tobytes()
                    previews.append(sha256(reference_lines).digest())
                    del rgb, reference_lines
                if i in targets:
                    samples[i] = sha256(expected).digest()
                assert values.max() <= 1023
                low += np.count_nonzero(values & 3)
            assert not ref.stdout.read(1) and ref.wait(timeout=10) == 0
            # Run previews in display order as a second pass. Interleaving
            # every request with a repeat could evict a useful B picture.
            for i, expected_rgb in enumerate(previews):
                if sha256(frame(i | (1 << 29))).digest() != expected_rgb:
                    raise AssertionError((path.name, 'SDR preview', i))
            for i in targets:
                assert sha256(frame(i)).digest() == samples[i], (path.name, 'seek', i)
            proc.stdin.close()
            assert not proc.stdout.read(1) and proc.wait(timeout=10) == 0
        finally:
            for child in (proc, ref):
                if child.poll() is None:
                    child.kill()
    return count, len(targets), low, count*size//2


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference', required=True, type=Path)
    parser.add_argument('--host', type=Path)
    parser.add_argument('--look-ahead', action='store_true', help='request an overlapping decode')
    parser.add_argument('--sdr-preview', action='store_true',
                        help='also compare native RGB rows against the desktop conversion')
    parser.add_argument('movies', nargs='+', type=Path)
    args = parser.parse_args()
    for movie in args.movies:
        count, seeks, low, total = compare(movie.resolve(), args.reference.resolve(),
                                          args.host.resolve() if args.host else None,
                                          look_ahead=args.look_ahead, preview=args.sdr_preview)
        print(f'{movie.name}: {count} exact 10-bit frames, {seeks} seeks, '
              f'{low}/{total} samples with nonzero low bits'
              + (f', {count} exact SDR previews' if args.sdr_preview else ''), flush=True)
