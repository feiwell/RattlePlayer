"""Offline colr tests using the existing avc1, hvc1 and hev1 clips."""
from pathlib import Path
import struct
import tempfile

from avc_vectors import FIXTURES, request
from color_vectors import COLOR, QUERY
from video_vectors import _box


def with_colr(data, boxes, *, before=False):
    """Replace the first visual entry's colr boxes in a fixture with moov last."""
    data = bytearray(data)
    parents = []
    pos = data.index(b'mdat')
    for tag in (b'moov', b'trak', b'mdia', b'minf', b'stbl', b'stsd'):
        pos = data.index(tag, pos+4)-4
        parents.append(pos)
    entry = pos+16
    assert data[entry+4:entry+8] in (b'avc1', b'hvc1', b'hev1')
    parents.append(entry)
    start = entry+86
    end = entry+struct.unpack_from('>I', data, entry)[0]
    tail = bytearray()
    pos = start
    while pos < end:
        size, name = struct.unpack_from('>I4s', data, pos)
        assert 8 <= size <= end-pos
        if name != b'colr':
            tail.extend(data[pos:pos+size])
        pos += size
    payload = boxes+tail if before else tail+boxes
    for pos in parents:
        size, = struct.unpack_from('>I', data, pos)
        assert pos+size >= end
        struct.pack_into('>I', data, pos, size+len(payload)-(end-start))
    data[start:end] = payload
    return bytes(data)


def nclx(full, primaries, transfer, matrix):
    return _box(b'colr', struct.pack('>4s3HB', b'nclx', primaries, transfer, matrix, full << 7))


def check_box_sizes(binary, path, baseline, rgb):
    # moov is last, so converting its header leaves every mdat offset intact.
    # Vary the nested colr independently to exercise both header readers.
    raw = with_colr(baseline, rgb)
    path.write_bytes(raw)
    expected = request(binary, 'frames', path, QUERY+bytes(4))
    start = raw.index(b'moov', raw.index(b'mdat'))-4
    size, = struct.unpack_from('>I', raw, start)
    assert start+size == len(raw)
    extended = struct.pack('>I4sQ', 1, b'moov', size+8)
    ok = (
        raw[:start]+bytes(4)+raw[start+4:],
        raw[:start]+extended+raw[start+8:],
        with_colr(baseline, bytes(4)+rgb[4:]),
    )
    for data in ok:
        path.write_bytes(data)
        assert request(binary, 'frames', path, QUERY+bytes(4)) == expected
    bad = [raw[:start]+extended[:i] for i in (1, 7, 8, 15)]
    for n in (0, 8, 15, size+9, (1 << 32)+size+8, (1 << 64)-1):
        bad.append(raw[:start]+struct.pack('>I4sQ', 1, b'moov', n)+raw[start+8:])
    for n in (2, 7, len(rgb)+1, 0xffffffff):
        bad.append(with_colr(baseline, struct.pack('>I', n)+rgb[4:]))
    for i, data in enumerate(bad):
        path.write_bytes(data)
        assert not request(binary, 'probe', path, success=False), i
    print(f'MP4 extents: {len(ok)} equivalent zero / extended boxes and {len(bad)} invalid cases passed')


def check_tables(binary, path, baseline):
    # Widen the video chunk offsets without moving the compressed payload.
    parents = []
    pos = baseline.index(b'mdat')
    for tag in (b'moov', b'trak', b'mdia', b'minf', b'stbl'):
        pos = baseline.index(tag, pos+4)-4
        parents.append(pos)
    stbl = pos
    offset = baseline.index(b'stco', stbl)-4
    size, _, flags, count = struct.unpack_from('>I4sII', baseline, offset)
    assert flags == 0 and size == 16+count*4
    entries = struct.unpack_from(f'>{count}I', baseline, offset+16)
    wide = bytearray(baseline)
    wide[offset:offset+size] = _box(b'co64', struct.pack(f'>II{count}Q', 0, count, *entries))
    for pos in parents:
        parent_size, = struct.unpack_from('>I', wide, pos)
        struct.pack_into('>I', wide, pos, parent_size+4*count)
    path.write_bytes(baseline)
    original = request(binary, 'frames', path, QUERY+bytes(4))
    path.write_bytes(wide)
    assert request(binary, 'frames', path, QUERY+bytes(4)) == original
    cases = 0
    for tag, stride in ((b'stts', 8), (b'stss', 4), (b'stsc', 12), (b'stco', 4), (b'co64', 8)):
        raw = wide if tag == b'co64' else baseline
        pos = raw.index(tag, stbl)-4
        size, _, flags, count = struct.unpack_from('>I4sII', raw, pos)
        assert flags == 0 and size == 16+count*stride
        for field, value in [(8, 1), (8, 0x01000000), (12, 0), (12, count+1),
                             (12, 500001), (12, 0xffffffff)]:
            bad = bytearray(raw)
            struct.pack_into('>I', bad, pos+field, value)
            path.write_bytes(bad)
            assert not request(binary, 'probe', path, success=False), (tag, field, value)
            cases += 1
    print(f'MP4 fixed tables: identical stco/co64 first frame and {cases} invalid cases passed')


def check_mp4_color(binary):
    baseline = (FIXTURES/'baseline.mp4').read_bytes()
    hevc = (FIXTURES/'hevc/p.mp4').read_bytes()
    hev1 = (FIXTURES/'hevc10/hev1.mp4').read_bytes()
    full = (FIXTURES/'color/full.mp4').read_bytes()
    pq = (FIXTURES/'color/Color-PQ.mp4').read_bytes()
    quicktime = baseline[:8] + b'qt  ' + baseline[12:]
    rgb = nclx(1, 1, 13, 6)
    legacy = _box(b'colr', struct.pack('>4s3H', b'nclc', 9, 18, 9))
    profile = _box(b'colr', b'rICC'+bytes(32))
    unknown = _box(b'colr', b'test'+rgb)
    extended = struct.pack('>I4sQ', 1, b'colr', len(rgb)+8)+rgb[8:]
    # Change only the VUI primaries and matrix to code 2 (unspecified).
    # FFmpeg trace_headers locates them at unescaped SPS bits 213 and 229.
    partial = bytearray(pq)
    pos = partial.index(b'\x42\x01', partial.index(b'hvcC'))+29
    assert partial[pos:pos+4] == bytes.fromhex('a8 48 80 48')
    partial[pos:pos+4] = bytes.fromhex('a8 10 80 10')
    ok = (
        # Baseline AVC has no video_signal_type. ICC and unknown types may
        # coexist with the numerical colour description, in either order.
        (baseline, rgb, (1, 1, 13, 6)),
        (baseline, profile+extended+unknown, (1, 1, 13, 6)),
        (baseline, nclx(0, 1, 1, 1)+_box(b'colr', b'prof'+bytes(64)), (0, 1, 1, 1)),
        (baseline, profile+unknown, (0, 2, 2, 2)),
        (baseline, nclx(1, 255, 255, 255), (1, 255, 255, 255)),
        (quicktime, legacy, (0, 9, 18, 9)),
        # Both limited and full range are explicit in these HEVC SPSes.
        (hevc, rgb, (0, 1, 13, 6)),
        (hev1, rgb, (0, 1, 13, 6)),
        (full, nclx(0, 1, 1, 1), (1, 1, 1, 1)),
        (full, legacy, (1, 9, 18, 9)),
        (pq, rgb, (0, 9, 16, 9)),
        (partial, rgb, (0, 1, 16, 6)),
    )
    bad = [
        rgb+rgb, legacy+legacy, rgb+legacy, legacy+rgb, rgb+profile+rgb,
        rgb[:-1]+b'\x81', rgb[:-1]+b'\x40', rgb[:-1], extended[:-1],
        nclx(0, 256, 1, 1), nclx(0, 1, 0x110, 1), nclx(0, 1, 1, 0xffff),
        _box(b'colr', b'nclc\x00\x01\x00\x01\x01\x09'),
    ]
    for box in (rgb, legacy):
        bad.extend(_box(b'colr', box[8:end]) for end in range(8, len(box)))
        bad.append(_box(b'colr', box[8:]+b'\x00'))

    with tempfile.TemporaryDirectory() as folder:
        for i, (data, boxes, expected) in enumerate(ok):
            path = Path(folder)/('sample.mov' if data is quicktime else 'sample.mp4')
            path.write_bytes(data)
            original = request(binary, 'frames', path, bytes(4))
            header = request(binary, 'probe', path)
            path.write_bytes(with_colr(data, boxes, before=i % 2 == 1))
            assert request(binary, 'probe', path) == header
            reply = request(binary, 'frames', path, QUERY+bytes(4)+QUERY)
            color = struct.pack('<II4B', COLOR, 4, *expected)
            assert reply == color+original+color, (i, expected, reply[:12])
        path = Path(folder)/'invalid.mp4'
        for i, boxes in enumerate(bad):
            path.write_bytes(with_colr(baseline, boxes))
            assert not request(binary, 'probe', path, success=False), i
        check_box_sizes(binary, path, baseline, rgb)
        check_tables(binary, path, baseline)
    print(f'MP4/MOV colr: {len(ok)} fallback, priority and frame checks, {len(bad)} invalid cases passed')


if __name__ == '__main__':
    import sys
    check_mp4_color(Path(sys.argv[1]).resolve())
