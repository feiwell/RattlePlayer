"""Native AVC/HEVC access units with 1, 2 or 4 byte NAL lengths.

FFmpeg 7.1 encoded one 64x64 black frame from lavfi color=black:size=64x64:rate=24
using libx264 or libx265 (pools=none:frame-threads=1:info=0). The constants
below are the avcC/hvcC payload and the IDR only. Both were independently
decoded as 4096 bytes of Y=16 and 2048 bytes of Cb/Cr=128.
"""
from pathlib import Path
import struct
import tempfile

from avc_vectors import request
from mkv_color_vectors import _mkv
from mkv_vectors import _block, _element as e


AVC = (
    '0164000affe100186764000aacd94426c044000003000400000300c03c48965801000668ebe3cb22c0fdf8f800',
    '658884002bfffef6737c0a6b6db0952e0576f696372d3cef59a07c03fc6501',
)
HEVC = (
    '0101600000009000000000001ef000fcfdf8f800000f03a00001001840010c01ffff01600000030090000003'
    '000003001e959809a10001002842010101600000030090000003000003001ea020810596566924caf016808000'
    '0003008000000c04a2000100074401c172b42240',
    '2801af1d80f7015bfff24efeccf0',
)
BLACK = struct.pack('<II', 0, 6144) + b'\x10'*4096 + b'\x80'*2048


def _sample(config, hevc, width, body):
    # Set only lengthSizeMinusOne. Preserve the other bits of this byte.
    cfg = bytearray.fromhex(config)
    index = 21 if hevc else 4
    cfg[index] = cfg[index] & 0xfc | (width-1)
    codec = b'V_MPEGH/ISO/HEVC' if hevc else b'V_MPEG4/ISO/AVC'
    entry = (e(0xd7, 1)+e(0x73c5, 1)+e(0x83, 1)+e(0x86, codec)
             +e(0x63a2, bytes(cfg))+e(0x23e383, 100000000))
    dims = e(0xb0, 64)+e(0xba, 64)
    return _mkv((entry, dims, _block(1, 0, body)), b'')


def check_nal(binary):
    valid = invalid = 0
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/'prefix.mkv'
        for hevc, (config, hex_idr) in ((False, AVC), (True, HEVC)):
            idr = bytes.fromhex(hex_idr)
            for width in (1, 2, 3, 4):
                def pack(nal):
                    return len(nal).to_bytes(width, 'big') + nal

                frame = pack(idr)
                if width == 3:
                    path.write_bytes(_sample(config, hevc, width, frame))
                    assert not request(binary, 'probe', path, success=False)
                    invalid += 1
                    continue
                # Header-only filler is enough for the player's framing
                # parser. An HEVC two-byte minimum differs from AVC's one.
                filler = pack(b'\x4c\x01' if hevc else b'\x0c')
                ok = [frame, filler+frame+filler]
                bad = [frame[:-1], frame+bytes(width), bytes(width)+frame,
                       frame+b'\xff'*width, filler+frame[:-1]]
                bad.extend(frame+bytes(n) for n in range(1, width))
                if hevc:
                    bad.append(frame+pack(b'\x4c'))
                    if width == 1:
                        ok.append(filler*4095+frame)
                        bad.append(filler*4096+frame)
                for sample in ok:
                    path.write_bytes(_sample(config, hevc, width, sample))
                    assert request(binary, 'frames', path, bytes(4)) == BLACK, (hevc, width)
                    valid += 1
                for i, sample in enumerate(bad):
                    path.write_bytes(_sample(config, hevc, width, sample))
                    assert not request(binary, 'frames', path, bytes(4), success=False), (hevc, width, i)
                    invalid += 1
    print(f'AVC/HEVC NAL spans: {valid} exact pictures, {invalid} invalid cases passed')


if __name__ == '__main__':
    import sys
    check_nal(Path(sys.argv[1]).resolve())
