"""One 21x12 CTU Main 10 WPP slice per picture, with partial right/bottom CTUs.

Generate rows10.mp4 with imageio FFmpeg 7.1 and x265 using the arguments below.
The display crop is 1306x738 from 1312x744 coded pixels. No audio is present.

    -f lavfi -i testsrc2=size=1306x738:rate=24:duration=0.25,format=yuv420p10le
    -an -c:v libx265 -preset fast -pix_fmt yuv420p10le -tag:v hvc1 -x265-params
    pools=2:frame-threads=1:log-level=error:info=0:scenecut=0:wpp=1:ctu=64:slices=1:keyint=6:bframes=2:b-adapt=0:open-gop=0:crf=35

Run with a core binary. Optional --reference FFMPEG compares all samples
directly. The regular regression uses the stored raw planar SHA-256.
"""
from hashlib import sha256
from pathlib import Path
import struct
import subprocess
import tempfile

from avc_vectors import FIXTURES, request


CLIP = FIXTURES/'hevc-wpp'/'rows10.mp4'
SOURCE = 'a512a4bbc4e18d0c9dc878484e6489ae6f1641459f06c4ee4fa2935393d4d949'
YUV = 'caeeff40923c38b8a563246e5338b6cb937750e0f377bcdba6f07b96e2bafba4'
SIZE = 1306*738*3
STRIDE = SIZE+8


def row_starts(data, nal, first, width):
    # FFmpeg 7.1 trace_headers positions include the two NAL header bytes.
    # These three headers have no escapes. Entry lengths count escaped bytes.
    end = first+11*width
    header = data[nal:nal+end//8+1]
    assert b'\x00\x00\x03' not in header
    bits = f'{int.from_bytes(header, "big"):0{len(header)*8}b}'
    assert bits[first-14:first-7] == '0001100'  # ue(11) entry offsets
    assert int(bits[first-7:first], 2) == width
    assert bits[end:] == '1'+'0'*(7-end%8)
    starts = [nal+len(header)]
    for i in range(first, end, width):
        starts.append(starts[-1]+1+int(bits[i:i+width], 2))
    assert starts[-1]+2 <= nal+struct.unpack_from('>I', data, nal-4)[0]
    return starts


def corrupt_rows(data):
    # Decode order starts with IDR 0, P 3 and B 2. Include the first
    # row, all four worker lanes, a reused lane and the short last row.
    for target, nal, first, width in [(0, 48, 48, 12), (3, 10916, 83, 11), (2, 17563, 75, 8)]:
        starts = row_starts(data, nal, first, width)
        for row in ((0, 1, 6, 8, 11) if target == 0 else (0, 6, 11)):
            pos = starts[row]
            # Only the first nine bits change. 511 is outside [0,509].
            # No emulation-prevention byte or entry boundary is affected.
            assert b'\x00\x00\x03' not in data[pos-2:pos+4]
            word, = struct.unpack_from('>H', data, pos)
            assert word >> 7 < 510
            changed = bytearray(data)
            struct.pack_into('>H', changed, pos, word | 0xff80)
            yield ('CABAC init', target, row), target, changed
        if target == 0:
            # Corrupt only a padding bit after the stop bit. Row 6 has
            # already published all CTU edges when alignment is checked.
            changed = bytearray(data)
            pos = starts[7]-1
            assert changed[pos] == 0xc0
            changed[pos] |= 1
            yield ('alignment', target, 6), target, changed


def keys(order):
    return struct.pack(f'<{len(order)}I', *order)


def read_frames(binary, order):
    data = memoryview(request(binary, 'frames', CLIP, keys(order)))
    assert len(data) == len(order)*STRIDE
    frames = []
    for i, target in enumerate(order):
        assert struct.unpack_from('<II', data, i*STRIDE) == (target, SIZE)
        frames.append(data[i*STRIDE+8:(i+1)*STRIDE])
    return frames


def check_hevc_wpp(binary, reference=None):
    data = CLIP.read_bytes()
    assert sha256(data).hexdigest() == SOURCE
    header = request(binary, 'probe', CLIP)
    assert struct.unpack('<4sIIIIIIQQ', header) == (b'RPV1', 1306, 738, 7, 48000, 0, 6, 12288, 3072)
    old, new = 0xfffffffc, 0xfffffffb
    meta = request(binary, 'frames', CLIP, keys((old, new)))
    assert len(meta) == 88
    assert meta[:8] == struct.pack('<II', old, 36) and meta[44:52] == struct.pack('<II', new, 36)
    assert meta[8:44] == meta[52:]
    frames = read_frames(binary, range(6))
    digest = sha256()
    for frame in frames:
        digest.update(frame)
    assert digest.hexdigest() == YUV, 'WPP 10-bit planar output differs from FFmpeg'
    if reference:
        expected = subprocess.check_output([
            reference, '-nostdin', '-v', 'error', '-hwaccel', 'none', '-threads', '1',
            '-i', CLIP, '-an', '-fps_mode', 'passthrough', '-c:v', 'rawvideo',
            '-pix_fmt', 'yuv420p10le', '-f', 'rawvideo', 'pipe:1'], timeout=25)
        assert b''.join(frames) == expected, 'WPP direct reference mismatch'
    # Start a fresh process on a reordered B picture. Then seek backwards,
    # repeat a request and visit both ends of the GOP.
    seeks = (2, 0, 5, 1, 1, 4, 3)
    assert read_frames(binary, seeks) == [frames[i] for i in seeks]
    flag = 1 << 30
    order = (0, 1, 2, 3, 4, 5, 4, 0, 3, 2, 5, 1)
    commands = [i | flag for i in order]
    assert read_frames(binary, commands) == [frames[i] for i in order]
    # Mix flagged and ordinary requests. The last reply must have exactly
    # the command id sent, even if its pixels came from the cache.
    mixed = [flag, 0, flag | 3, 1, flag | 1, 4, 2]
    assert read_frames(binary, mixed) == [frames[i & ~flag] for i in mixed]

    rejected = 0
    with tempfile.TemporaryDirectory() as folder:
        bad = Path(folder)/'bad-row.mp4'
        idr = struct.pack('<II', 0, SIZE)+frames[0]
        for label, target, changed in corrupt_rows(data):
            bad.write_bytes(changed)
            assert request(binary, 'probe', bad) == header, (label, 'container rejected')
            # No partial picture, no following request after failure. For
            # inter pictures the previously delivered IDR remains intact.
            order = (0, target, 0) if target else (0, 1)
            try:
                proc = subprocess.run([binary, '--frames', bad], input=keys(order),
                                      capture_output=True, timeout=10)
            except subprocess.TimeoutExpired as error:
                raise AssertionError(f'WPP worker timeout at {label}') from error
            assert proc.returncode == 1 and proc.stdout == (idr if target else b''), (
                label, proc.returncode, len(proc.stdout), proc.stderr[-120:])
            if target == 3:
                # A bad speculative P frame must leave the previous IDR
                # complete, and fail only when that P frame is requested.
                first = struct.pack('<II', flag, SIZE)+frames[0]
                assert request(binary, 'frames', bad, keys((flag, 0))) == first+idr, label
                assert request(binary, 'frames', bad, keys((flag, 3, 0)), success=False) == first, label
            rejected += 1
    print(f'HEVC WPP: 6 exact Main 10 frames, {len(seeks)} seeks, {len(commands)+len(mixed)} pipelined/mixed, {rejected} bad rows rejected')


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('--reference')
    args = parser.parse_args()
    check_hevc_wpp(args.binary.resolve(), args.reference)
