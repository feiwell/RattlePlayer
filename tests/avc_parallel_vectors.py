"""Parallel AVC High regression. Generate slices4.mp4 with imageio FFmpeg 7.1.

    -f lavfi -i testsrc2=size=1280x720:rate=24:duration=0.25 -an
    -c:v libx264 -threads:v 1 -preset fast -profile:v high -pix_fmt yuv420p
    -crf 34 -x264-params slices=4:keyint=6:scenecut=0:bframes=2:b-adapt=0:open-gop=0:cabac=1

The normal check uses the stored FFmpeg raw I420 hash. Optional --reference
FFMPEG compares every byte independently, including both chroma planes.
"""
from hashlib import sha256
from pathlib import Path
import struct
import subprocess
import tempfile

from avc_vectors import FIXTURES, request
from mkv_vectors import HEADER, ENTRY, STATUS


CLIP = FIXTURES/'avc-parallel'/'slices4.mp4'
SOURCE = '21d2a1a2fe0e4ea5f7637c9e77973bb8c9d28762582b334bd8088bf6a055d7e8'
YUV = '8fc2837993a13ab000b7a9d2a47661e91ef8f431414c248499bf9e5b880aba20'
SIZE = 1280*720*3//2
STRIDE = SIZE+8


def slice_starts(data, entry):
    _, pos, length = entry
    end = pos+length
    starts = []
    addresses = []
    while pos < end:
        size, = struct.unpack_from('>I', data, pos)
        pos += 4
        assert 4 <= size <= end-pos
        if data[pos] & 31 in (1, 5):
            starts.append(pos)
            # The first three bytes after the NAL header hold the complete
            # Exp-Golomb first_mb_in_slice for all 24 slices in this fixture.
            prefix = int.from_bytes(data[pos+1:pos+4], 'big')
            zeros = 24-prefix.bit_length()
            assert zeros <= 11
            addresses.append((prefix >> (23-2*zeros))-1)
        pos += size
    # All boundaries fall on complete rows of 80 macroblocks. The unequal
    # slice heights exercise conversion between local and reference rows.
    assert addresses == [0, 880, 1840, 2720], addresses
    return starts


def invalid_slices(data, starts):
    # Decode order begins IDR 0, P 3, B 1. FFmpeg trace_headers reports
    # slice_beta_offset_div2 ending at bits 60/62/64, 64/66/68, 63/65/67
    # (exclusive) of the non-initial slices. CABAC starts on the next
    # aligned byte, without any preceding escape in these short headers.
    for target in (0, 3, 1):
        lengths = (8, 8, 8) if target == 0 else (8, 9, 9)
        for i, header in enumerate(lengths, 1):
            nal = starts[target][i]
            pos = nal+header
            assert b'\x00\x00\x03' not in data[nal:pos+4]
            word, = struct.unpack_from('>H', data, pos)
            assert word >> 7 < 510
            changed = bytearray(data)
            struct.pack_into('>H', changed, pos, word | 0xff80)
            yield ('CABAC 511', target, i), target, changed

        # The last slice can decode in isolation but its POC disagrees
        # with the other three. Reject the whole picture before delivery.
        nal = starts[target][3]
        pos = 44 if target == 0 else 41
        field = int.from_bytes(data[nal:nal+8], 'big') >> (64-pos-6)
        assert field & 63 == target*2
        changed = bytearray(data)
        bit = pos+5
        changed[nal+bit//8] ^= 1 << (7-bit%8)
        yield ('POC mismatch', target, 3), target, changed


def keys(order):
    return struct.pack(f'<{len(order)}I', *order)


def check_avc_parallel(binary, reference=None):
    data = CLIP.read_bytes()
    assert sha256(data).hexdigest() == SOURCE
    header = request(binary, 'probe', CLIP)
    assert HEADER.unpack(header) == (b'RPV1', 1280, 720, 5, 48000, 0, 6, 12288, 3072)
    index = request(binary, 'video', CLIP, b'q')[HEADER.size:-STATUS.size]
    assert len(index) == 6*ENTRY.size
    starts = [slice_starts(data, entry) for entry in ENTRY.iter_unpack(index)]
    assert sorted(range(6), key=lambda i: starts[i][0]) == [0, 3, 1, 2, 5, 4]

    def frames(order):
        reply = memoryview(request(binary, 'frames', CLIP, keys(order)))
        assert len(reply) == len(order)*STRIDE
        for i, target in enumerate(order):
            pos = i*STRIDE
            assert struct.unpack_from('<II', reply, pos) == (target, SIZE)
            yield reply[pos+8:pos+STRIDE]

    baseline = list(frames(range(6)))
    raw = b''.join(baseline)
    assert sha256(raw).hexdigest() == YUV, 'parallel AVC differs from FFmpeg'
    if reference:
        expected = subprocess.check_output([
            reference, '-nostdin', '-v', 'error', '-hwaccel', 'none', '-threads', '1',
            '-i', CLIP, '-an', '-fps_mode', 'passthrough', '-c:v', 'rawvideo',
            '-pix_fmt', 'yuv420p', '-f', 'rawvideo', 'pipe:1'], timeout=25)
        assert raw == expected, 'parallel AVC direct reference mismatch'
    seeks = (1, 0, 5, 2, 2, 4, 3)
    assert list(frames(seeks)) == [baseline[i] for i in seeks]
    flag = 1 << 30
    order = (0, 1, 2, 3, 4, 5, 4, 0, 3, 2, 5, 1)
    commands = [i | flag for i in order]
    assert list(frames(commands)) == [baseline[i] for i in order]
    # Mix flagged and ordinary requests. The last reply must have exactly
    # the command id sent, even if its pixels came from the cache.
    mixed = [flag, 0, flag | 3, 1, flag | 1, 4, 2]
    assert list(frames(mixed)) == [baseline[i & ~flag] for i in mixed]

    rejected = 0
    with tempfile.TemporaryDirectory() as folder:
        bad = Path(folder)/'bad-slice.mp4'
        idr = struct.pack('<II', 0, SIZE)+baseline[0]
        for label, target, changed in invalid_slices(data, starts):
            bad.write_bytes(changed)
            assert request(binary, 'probe', bad) == header, (label, 'container rejected')
            order = (0, target, 0) if target else (0, 1)
            # An earlier IDR may have been delivered. Never return a partial
            # frame or serve the request following the failed picture.
            reply = request(binary, 'frames', bad, keys(order), success=False)
            assert reply == (idr if target else b''), (label, len(reply))
            if target == 3:
                # A bad speculative P frame must leave the previous IDR
                # complete, and fail only when that P frame is requested.
                first = struct.pack('<II', flag, SIZE)+baseline[0]
                assert request(binary, 'frames', bad, keys((flag, 0))) == first+idr, label
                assert request(binary, 'frames', bad, keys((flag, 3, 0)), success=False) == first, label
            rejected += 1
    print(f'AVC parallel: 6 exact frames, {len(seeks)} seeks, {len(commands)+len(mixed)} pipelined/mixed, {rejected} bad slices rejected')


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('--reference')
    args = parser.parse_args()
    check_avc_parallel(args.binary.resolve(), args.reference)
