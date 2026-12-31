"""Offline MP4/MOV sample aspect ratio and frame protocol regression."""
from pathlib import Path
import struct
import tempfile

from avc_vectors import FIXTURES, request
from color_vectors import QUERY
from mkv_vectors import HEADER
from mp4_color_vectors import with_colr, nclx
from video_vectors import _box


GEOMETRY = 0xfffffffc
ASK = struct.pack('<I', GEOMETRY)
SQUARE = _box(b'pasp', struct.pack('>II', 1, 1))


def with_pasp(raw, x, y, *, before=False, extended=False):
    """Rebuild the visual entry of the single-track test fixtures or baseline."""
    # Use the existing moov-last fixture builder. Turn the original pasp
    # into a sibling free box and pass any existing colr back unchanged.
    assert raw.count(b'pasp') == raw.count(SQUARE) <= 1
    if SQUARE in raw:
        raw = raw.replace(SQUARE, _box(b'free', bytes(8)))
    color = b''
    if b'colr' in raw:
        pos = raw.index(b'colr')-4
        size, = struct.unpack_from('>I', raw, pos)
        color = raw[pos:pos+size]
        assert raw.count(b'colr') == 1 and len(color) == size
    box = b''
    if x is not None:
        data = struct.pack('>II', x, y)
        box = struct.pack('>I4sQ', 1, b'pasp', 24)+data if extended else _box(b'pasp', data)
    return with_colr(raw, box+color if before else color+box, before=before)


def _escape(rbsp):
    out = bytearray()
    for byte in rbsp:
        if byte < 4 and out.endswith(b'\0\0'):
            out.append(3)
        out.append(byte)
    return bytes(out)


def with_sar(raw, avc, idc, ext=None):
    """Change just the SPS aspect field of baseline.mp4 or hevc/p.mp4.

    The offsets below were measured in unescaped NAL bits with FFmpeg
    trace_headers. Neither source repeats the SPS in its picture samples.
    """
    assert (idc == 255) == (ext is not None)
    raw = with_pasp(raw, None, None)
    tag = b'avcC' if avc else b'hvcC'
    box = raw.index(tag, raw.index(b'moov'))-4
    size, = struct.unpack_from('>I', raw, box)
    config = raw[box+8:box+size]
    start = 8 if avc else config.index(b'\x42\x01')
    count, = struct.unpack_from('>H', config, start-2)
    sps = config[start:start+count]
    rbsp = sps.replace(b'\0\0\x03', b'\0\0')
    assert _escape(rbsp) == sps
    pos = 70 if avc else 192
    bits = ''.join(f'{b:08b}' for b in rbsp)
    assert bits[pos-1:pos+8] == '100000001'
    field = f'{idc:08b}' + (f'{ext[0]:016b}{ext[1]:016b}' if ext else '')
    bits = bits[:pos]+field+bits[pos+8:]
    updated = _escape(int(bits, 2).to_bytes(len(bits)//8, 'big'))
    config = config[:start-2]+struct.pack('>H', len(updated))+updated+config[start+count:]
    # Keep mdat offsets fixed. Replace the original decoder config by a
    # free box of the same size, and add its replacement as a sibling.
    raw = raw[:box+4]+b'free'+raw[box+8:]
    return with_colr(raw, _box(tag, config))


def _vui(binary, path):
    checks = 0
    for avc, name in ((True, 'baseline.mp4'), (False, 'hevc/p.mp4')):
        original = FIXTURES/name
        raw = original.read_bytes()
        header = request(binary, 'probe', original)
        _, w, h, *_ = HEADER.unpack(header)
        order = struct.pack('<3I', 0, 1, 0)
        legacy = request(binary, 'frames', original, QUERY+order)
        for idc, ext, (x, y) in (
                (2, None, (12, 11)), (14, None, (4, 3)), (16, None, (2, 1)),
                (255, (101, 97), (101, 97)), (255, (65535, 65534), (65535, 65534)),
                # The remaining cases exercise this player's limits and
                # fallback policy, not third-party renderer acceptance.
                (255, (65535, 1), (65535, 1)),
                (255, (0, 1), (1, 1)), (255, (1, 0), (1, 1)),
                (0, None, (1, 1)), (17, None, (1, 1))):
            updated = with_sar(raw, avc, idc, ext)
            for container in (False, True):
                if container:
                    # Explicit square pixels override even a nonsquare SPS.
                    updated = with_pasp(updated, 1, 1)
                path.write_bytes(updated)
                assert request(binary, 'probe', path) == header
                ratio = (w, h) if container else (w*x, h*y)
                meta = struct.pack('<II4sQQ4I', GEOMETRY, 36, legacy[8:12], *ratio, 0, 0, 0, 0)
                reply = request(binary, 'frames', path, ASK+QUERY+order+ASK)
                assert reply == meta+legacy+meta, (name, idc, ext, container, reply[:44], meta)
                checks += 1
    return checks


def check_mp4_aspect(binary):
    # The first three advertise square pixels in VUI and in the container.
    # The last two have neither, as checked with FFmpeg trace_headers.
    clips = ('baseline.mp4', 'hevc/p.mp4', 'hevc10/hev1.mp4',
             'avc-color/AVC-Untagged.mp4', 'color/Color-PQ.mp4')
    maximum = 0xffffffff
    ratios = ((None, None), (1, 1), (16, 15), (6, 8), (1, maximum),
              (maximum, 1), (maximum, maximum-1))
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/'aspect.mp4'
        for clip in clips:
            original = FIXTURES/clip
            raw = original.read_bytes()
            header = request(binary, 'probe', original)
            _, w, h, *_ = HEADER.unpack(header)
            control = request(binary, 'video', original, b'q')
            frames = struct.pack('<3I', 0, 1, 0)
            legacy = request(binary, 'frames', original, QUERY+frames)
            color = legacy[8:12]
            for index, (x, y) in enumerate(ratios):
                updated = with_pasp(raw, x, y, before=index % 2 == 1, extended=index == 3)
                if index == 3:
                    updated = updated[:8]+b'qt  '+updated[12:]
                path.write_bytes(updated)
                assert request(binary, 'probe', path) == header, clip
                assert request(binary, 'video', path, b'q') == control, clip
                meta = struct.pack('<II4sQQ4I', GEOMETRY, 36, color, w*(x or 1), h*(y or 1), 0, 0, 0, 0)
                reply = request(binary, 'frames', path, ASK+QUERY+frames+ASK)
                assert reply == meta+legacy+meta, (clip, x, y, reply[:44], meta)

        # Invalid pasp is rejected at probe time. The same bytes in
        # unrelated or skipped boxes must not be treated as an instruction.
        raw = (FIXTURES/'avc-color/AVC-Untagged.mp4').read_bytes()
        full = _box(b'pasp', struct.pack('>II', 4, 3))
        bad = [SQUARE+SQUARE, SQUARE+nclx(1, 1, 1, 1)+full, full+SQUARE,
               struct.pack('>I4sQ', 1, b'pasp', 25)+full[8:]]
        bad.extend(_box(b'pasp', struct.pack('>II', x, y)) for x, y in ((0, 0), (0, 1), (1, 0)))
        bad.extend(_box(b'pasp', full[8:8+n]) for n in range(8))
        bad.append(_box(b'pasp', full[8:]+b'\0'))
        for i, invalid in enumerate(bad):
            path.write_bytes(with_colr(raw, invalid))
            assert not request(binary, 'probe', path, success=False), (i, invalid)
        path.write_bytes(with_colr(raw, _box(b'free', full)+_box(b'colr', b'prof'+SQUARE)))
        assert request(binary, 'frames', path, ASK) == request(binary, 'frames', FIXTURES/clips[3], ASK)
        vui = _vui(binary, path)

    print(f'MP4/MOV pasp: {len(clips)*len(ratios)} ratio and unchanged plane checks, '
          f'{vui} AVC/HEVC VUI fallback and override cases, {len(bad)} invalid inputs '
          'and nested distractors passed')


if __name__ == '__main__':
    import sys
    check_mp4_aspect(Path(sys.argv[1]).resolve())
