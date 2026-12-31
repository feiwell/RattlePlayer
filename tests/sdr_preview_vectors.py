"""Test optional RGB;L output without a desktop or NumPy dependency.

The digests are for the six FFmpeg-matched rows10 images processed by
desktop.color.image at depth 10, RGB reshaped to (738,1306,3) and transposed
to (738,3,1306). The last two luma columns exercise the non-vector tail.
"""
from hashlib import sha256
from pathlib import Path
import struct
import tempfile

from avc_vectors import FIXTURES, request
from hevc_wpp_vectors import CLIP, SIZE, STRIDE, keys
from mp4_color_vectors import nclx, with_colr


RGB = 1 << 29
AHEAD = 1 << 30
CASES = [
    ((0, 2, 2, 2), '07f5b35ce3aa538ac13bebea8c19940508306c2f785e0965e76532eeecaef359'),
    ((0, 1, 1, 1), 'b5ee4dbcb9ea83f65a03c0bddc5df988b7f0fdd0d1f1bbf91375c20b062258d0'),
    ((0, 1, 1, 9), '56ea626b8d980ecf52a0a4254caeaaac927c9826ffc1d1a99ddf5da4c12f17ca'),
]


def check_sdr_preview(binary):
    data = CLIP.read_bytes()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/'preview.mp4'
        for tags, expected in CASES:
            path.write_bytes(with_colr(data, nclx(*tags)))
            commands = [0xfffffffa]+[RGB | i | (AHEAD if i % 2 == 0 else 0) for i in range(6)]
            reply = memoryview(request(binary, 'frames', path, keys(commands)))
            assert len(reply) == 44+6*STRIDE
            assert struct.unpack_from('<II4B', reply) == (commands[0], 36, *tags)
            digest = sha256()
            for i, command in enumerate(commands[1:]):
                offset = 44+i*STRIDE
                assert struct.unpack_from('<II', reply, offset) == (command, SIZE)
                digest.update(reply[offset+8:offset+STRIDE])
            assert digest.hexdigest() == expected, tags
            # Reusing an SDR preview cannot replace the underlying Main 10 picture.
            order = [2, RGB | 2, AHEAD | 2]
            mixed = memoryview(request(binary, 'frames', path, keys(order)))
            assert len(mixed) == 3*STRIDE
            assert mixed[8:STRIDE] == mixed[2*STRIDE+8:]
            assert mixed[STRIDE+8:2*STRIDE] == reply[44+2*STRIDE+8:44+3*STRIDE]
        for tags in [(0, 9, 1, 9), (0, 1, 16, 1), (1, 1, 18, 1)]:
            path.write_bytes(with_colr(data, nclx(*tags)))
            assert not request(binary, 'frames', path, keys([RGB, 0]), success=False)
        for path in (FIXTURES/'baseline.mp4', FIXTURES/'color'/'limited709.mp4'):
            assert not request(binary, 'frames', path, keys([RGB | AHEAD, 0]), success=False)
    print('Main 10 preview: 18 exact RGB frames, 3 mixed requests per matrix, 5 unsupported cases')


if __name__ == '__main__':
    import sys
    check_sdr_preview(Path(sys.argv[1]).resolve())
