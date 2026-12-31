"""Matroska display units, post-crop dimensions and raw-frame compatibility."""
from pathlib import Path
import struct
import tempfile

from avc_vectors import FIXTURES, request
from color_vectors import QUERY
from mkv_color_vectors import _colour, _mkv, _reply, _video
from mkv_vectors import HEADER, _element as e
from multitrack_vectors import call


GEOMETRY = 0xfffffffc
ASK = struct.pack('<I', GEOMETRY)
ZERO = (0, 0, 0, 0)
EDGES = (0x54cc, 0x54bb, 0x54dd, 0x54aa)
UNIT, WIDTH, HEIGHT = 0x54b2, 0x54b0, 0x54ba


def geometry(crop=(), unit=None, width=None, height=None):
    # Mix field order. Left, top, right, bottom in the reply must be invariant.
    tags = list(zip(EDGES, crop))+[(WIDTH, width), (HEIGHT, height), (UNIT, unit)]
    return b''.join(e(tag, n) for tag, n in reversed(tags) if n is not None)


def _meta(tags, dims, crop):
    return struct.pack('<II4BQQ4I', GEOMETRY, 36, *tags, *dims, *crop)


def _non_square(config):
    # FFmpeg trace_headers confirmed the AVC VUI flag at bit 79. Insert
    # aspect_ratio_idc 14 (SAR 4:3) without moving other fields off-byte.
    assert config[6:8] == b'\x00\x19' and config[17:19] == b'\xea\x10'
    return config[:6]+b'\x00\x1a'+config[8:17]+b'\xeb\x0e'+config[18:]


def check_mkv_aspect(binary):
    avc = _video('Twilight-Slices.mp4', 7600, 480, 270)
    hevc = _video('hevc10/Twilight-10.mp4', 5015, 480, 270)
    edges = (5, 7, 6, 10)
    visible = (469, 253)
    max32 = 2**32-1
    max64 = 2**64-1
    good = [
        (b'', (480, 270), ZERO),
        (geometry(edges), visible, edges),
        (geometry(edges, width=721), (721, 253), edges),
        (geometry(edges, 0, height=720), (469, 720), edges),
        (geometry(edges, b'', 640, 360), (640, 360), edges),
        (geometry((479, 0, 0, 269)), (1, 1), (479, 0, 0, 269)),
        (geometry((b'', b'', b'', b''), 0, 1, max32), (1, max32), ZERO),
        (geometry(edges, 0, max32, 1), (max32, 1), edges),
        (geometry(edges, 0, bytes(7)+b'\x20', 18), (32, 18), edges),
        (e(0xec, geometry(edges, 3, 4, 3)), (480, 270), ZERO),
    ]
    for unit in range(5):
        good.append((geometry(edges, unit), visible, edges))
        good.append((geometry(edges, unit, 12, 9), (12, 9), edges))
    bad = [
        geometry((5, 0, 475, 0)), geometry((0, 7, 0, 263)),
        geometry((1, 0, 480, 0), 3, 4, 3), geometry((0, 270, 0, 0)),
        geometry((max64, 0, max64, 0)), geometry((0, max64, 0, max64)),
        geometry(unit=5, width=4, height=3), geometry(unit=max64),
        b'\x54\xba\x82\x01', e(0x53b8, 1),
    ]
    for tag in (*EDGES, UNIT, WIDTH, HEIGHT):
        bad.extend([e(tag, 1)*2, e(tag, bytes(9))])
    for tag in (WIDTH, HEIGHT):
        bad += [e(tag, n) for n in (b'', 0, max32+1, max64)]
        bad += [e(tag, 1)+e(UNIT, unit) for unit in (1, 2, 3, 4)]

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/'几何 test.mkv'
        for video, codec, source, tags in (
                (avc, 5, 'Twilight-Slices.mp4', (1, 1, 1, 1)),
                (hevc, 7, 'hevc10/Twilight-10.mp4', (0, 1, 1, 1))):
            frame = request(binary, 'frames', FIXTURES/source, bytes(4))
            for i, (fields, dims, crop) in enumerate(good):
                # Display fields can precede PixelWidth/PixelHeight in EBML.
                entry, pixels, block = video
                shifted = (entry, fields+pixels if i % 2 else pixels+fields, block)
                path.write_bytes(_mkv(shifted, _colour(2, 1, 1, 1)))
                header = request(binary, 'probe', path)
                assert HEADER.unpack(header) == (b'RPV1', 480, 270, codec, 48000, 0, 1, 1000000, 100000)
                meta = _meta(tags, dims, crop)
                raw = request(binary, 'frames', path, ASK+QUERY+bytes(4)+ASK)
                assert raw == meta+_reply(*tags)+frame+meta, (codec, i, raw[:44], meta)
        for i, fields in enumerate(bad):
            path.write_bytes(_mkv(avc, fields))
            assert not request(binary, 'probe', path, success=False), (i, fields)

        # With only cropping use the VUI sample ratio. Any explicit display
        # size overrides it after filling a missing pixel axis from the crop.
        anamorphic = _video('Twilight-Slices.mp4', 7600, 480, 270, edit=_non_square)
        frame = request(binary, 'frames', FIXTURES/'Twilight-Slices.mp4', bytes(4))
        for fields, dims in [(geometry(edges, 4), (469*4, 253*3)),
                             (geometry(edges, 0, 400), (400, 253)),
                             (geometry(edges, 3, 5, 4), (5, 4))]:
            path.write_bytes(_mkv(anamorphic, fields))
            meta = _meta((0, 2, 2, 2), dims, edges)
            assert request(binary, 'frames', path, ASK+bytes(4)) == meta+frame

        path.write_bytes(_mkv(avc, geometry(edges, 3, 16, 9), isolated=True))
        for track in (2, 3):
            assert call(binary, 'frames', track, ASK, path) == _meta((0, 2, 2, 2), (16, 9), edges)
        assert not request(binary, 'frames', path, ASK[:3], success=False)
    print(f'MKV display: {2*len(good)} unchanged AVC/HEVC frames, {len(bad)} invalid inputs, '
          '3 SAR priority cases, 2 PCM track selections and short geometry request passed')


if __name__ == '__main__':
    import sys
    check_mkv_aspect(Path(sys.argv[1]).resolve())
