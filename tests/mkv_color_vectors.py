"""Offline Matroska Colour tests using original AVC and HEVC access units."""
from hashlib import sha256
from pathlib import Path
import struct
import tempfile

from avc_vectors import FIXTURES, request
from color_vectors import COLOR, QUERY
from mkv_vectors import HEADER, _block, _element as e
from multitrack_vectors import call


# FFmpeg 7.1 first-frame rawvideo, keyed by decoded byte length. The four
# original IDRs have distinct lengths here. VUI edits never change pixels.
PLANES = {
    194400: 'a138b7d230aa2734f02398bdc4a3da52dd9f458d157929105ccaa9fbbf94f7ae',
    388800: '1c4ce72b0856368610a4d74342f4016583afc57b29f4359eb9a584668c1b9733',
    124416: '724c6242cae5c9d70a0d0dfa8435a670200dedf0398b507f5bdab6f4db33a4a6',
    248832: 'c78e575214e00e7bc8f0585d3a2dc68eac7a5d8b63efbe1765f3c61ff703c7d0',
}


def _colour(r, p, t, m):
    # Mix field order and integer widths. Only Range uses Matroska numbering.
    return e(0x55b0, e(0x55b1, m)+e(0x55bb, p)+e(0x55b9, r)+e(0x55ba, t))


def _video(name, size, width, height, *, edit=None):
    """Read the first IDR and CodecPrivate from the fixed MP4 fixtures."""
    source = (FIXTURES/name).read_bytes()
    avc = b'avcC' in source
    at = source.index(b'avcC' if avc else b'hvcC')
    length = struct.unpack_from('>I', source, at-4)[0]-8
    config = source[at+4:at+4+length]
    if edit:
        config = edit(config)
    start = source.index(b'mdat')+4
    codec = b'V_MPEG4/ISO/AVC' if avc else b'V_MPEGH/ISO/HEVC'
    entry = (e(0xd7, 1)+e(0x73c5, 1)+e(0x83, 1)+e(0x86, codec)
             +e(0x63a2, config)+e(0x23e383, 100000000))
    return entry, e(0xb0, width)+e(0xba, height), _block(1, 0, source[start:start+size])


def _mkv(video, colour, *, isolated=False):
    entry, dims, picture = video
    header = e(0x1a45dfa3, e(0x4282, b'matroska')+e(0x4287, 4)+e(0x4285, 2))
    info = e(0x1549a966, e(0x2ad7b1, 1000000)+e(0x4d80, b'test')+e(0x5741, b'test'))
    tracks = e(0xae, entry+e(0xe0, dims+colour))
    if isolated:
        # Distractors in a disabled video, audio settings and a subtitle
        # TrackEntry cannot override the enabled Video/Colour.
        other = _colour(1, 9, 16, 9)
        disabled = e(0xae, e(0xd7, 5)+e(0x73c5, 5)+e(0xb9, 0)+e(0x83, 1)
                     +e(0x86, b'V_MPEG4/ISO/AVC')+e(0xe0, dims+other))
        fmt = e(0xb5, struct.pack('>f', 48000))+e(0x9f, 1)+e(0x6264, 16)
        audio = b''
        for number in (2, 3):
            audio += e(0xae, e(0xd7, number)+e(0x73c5, number)+e(0x83, 2)+e(0x86, b'A_PCM/INT/LIT')
                       +e(0xe1, fmt+other))
            picture += _block(number, 0, bytes(9600))
        subtitle = e(0xae, e(0xd7, 4)+e(0x73c5, 4)+e(0x83, 17)+e(0x86, b'S_TEXT/UTF8')+other)
        tracks = disabled+tracks+audio+subtitle
        picture += e(0xa0, _block(4, 0, b'Hello', 0, 0xa1)+e(0x9b, 100))
    cluster = e(0x1f43b675, e(0xe7, 0)+picture)
    return header+e(0x18538067, info+e(0x1654ae6b, tracks)+cluster)


def _without_signal(config):
    # End the HEVC SPS after an empty VUI. The first 28 bytes include
    # three emulation-prevention bytes. See color_vectors.optional_fields.
    pos = config.index(b'\x42\x01')
    size = struct.unpack_from('>H', config, pos-2)[0]
    assert config[pos+28:pos+30] == b'\x9b\x02'
    sps = config[pos:pos+28]+b'\x80\x08'
    return config[:pos-2]+struct.pack('>H', len(sps))+sps+config[pos+size:]


def _partial_vui(config):
    # Retain explicit limited range, BT.2020 primaries and PQ, but signal
    # matrix code 2 (unspecified). Only the MKV matrix should be used.
    pos = config.index(b'\x42\x01')+29
    assert config[pos:pos+4] == bytes.fromhex('a8 48 80 48')
    return config[:pos+3]+b'\x10'+config[pos+4:]


def _reply(*tags):
    return struct.pack('<II4B', COLOR, 4, *tags)


def check_mkv_color(binary):
    avc = _video('Twilight-Slices.mp4', 7600, 480, 270)
    ten = _video('hevc10/Twilight-10.mp4', 5015, 480, 270)
    full = _video('color/full.mp4', 2927, 384, 216)
    omitted = _video('color/full.mp4', 2927, 384, 216, edit=_without_signal)
    pq = _video('color/Color-PQ.mp4', 743, 384, 216)
    partial = _video('color/Color-PQ.mp4', 743, 384, 216, edit=_partial_vui)
    empty = e(0x55b0, b'')
    fallback = _reply(0, 2, 2, 2)
    hdr = _colour(2, 9, 18, 9)
    good = [
        (avc, b'', fallback),
        (avc, empty, fallback),
        (avc, e(0x55b0, e(0x55b9, b'')), fallback),
        (avc, _colour(0, 2, 2, 2), fallback),
        (avc, _colour(1, 1, 13, 6), _reply(0, 1, 13, 6)),
        (avc, _colour(2, 1, 1, 1), _reply(1, 1, 1, 1)),
        (avc, _colour(3, 9, 14, 9), _reply(0, 9, 14, 9)),
        (avc, _colour(b'\0\x02', bytes(7)+b'\x01', 255, 0), _reply(1, 1, 255, 0)),
        (avc, e(0x55b0, e(0x55ba, 13)), _reply(0, 2, 13, 2)),
        (avc, e(0x55b0, e(0x55b1, 5)+e(0xec, bytes(65536))+e(0x55bb, 6)), _reply(0, 6, 2, 5)),
        (avc, e(0x55b0, e(0x55d0, hdr)+e(0x55b2, 8)+e(0x55b9, 2)), _reply(1, 2, 2, 2)),
        (ten, hdr, _reply(0, 9, 18, 9)),  # explicit limited range from HEVC
        (full, _colour(1, 1, 1, 1), _reply(1, 1, 1, 1)),
        (omitted, hdr, _reply(1, 9, 18, 9)),
        (pq, _colour(2, 1, 1, 1), _reply(0, 9, 16, 9)),
        (partial, _colour(2, 1, 1, 1), _reply(0, 9, 16, 1)),
    ]
    bad = [empty+empty, empty+hdr, e(0x55b0, b'\x55'), e(0x55b0, b'\x55\xba\x82\x10'),
           e(0x55b0, b'\x55\xba\xff'), b'\x55\xb0\xff', b'\x55\xb0\x82\x01',
           e(0x55b0, e(0x55b9, 4)), e(0x55b0, e(0x55b9, 0)+e(0x55b9, 2))]
    for field in (0x55b9, 0x55bb, 0x55ba, 0x55b1):
        bad.extend(e(0x55b0, payload) for payload in
                   (e(field, 1)*2, e(field, 256), e(field, bytes(9)), e(field, 2**64-1)))
        if field != 0x55b9:
            bad.append(e(0x55b0, e(field, b'')))

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/'colour.mkv'
        for i, (video, tags, expected) in enumerate(good):
            path.write_bytes(_mkv(video, tags))
            value = request(binary, 'frames', path, QUERY+bytes(4))
            assert value[:12] == expected, (i, value[:12], expected)
            assert struct.unpack_from('<II', value, 12) == (0, len(value)-20)
            assert sha256(value[20:]).hexdigest() == PLANES[len(value)-20], i
        for i, tags in enumerate(bad):
            path.write_bytes(_mkv(avc, tags))
            assert not request(binary, 'probe', path, success=False), i

        # Same pixel payload on either selected sound track, before and after
        # the query. RPT1 retains correct subtitle offsets and track numbers.
        path.write_bytes(_mkv(avc, _colour(2, 1, 1, 1), isolated=True))
        catalog = request(binary, 'tracks', path)
        assert struct.unpack_from('<4sIII', catalog) == (b'RPT1', 2, 3, 1)
        assert struct.unpack_from('<IQQQI', catalog, len(catalog)-32) == (
            4, 0, 100000, path.read_bytes().index(b'Hello'), 5)
        frame = request(binary, 'frames', FIXTURES/'Twilight-Slices.mp4', bytes(4))
        expected = _reply(1, 1, 1, 1)
        for track in (2, 3):
            header = call(binary, 'probe', track, path=path)
            assert HEADER.unpack(header) == (b'RPV1', 480, 270, 5, 48000, 1, 1, 1000000, 100000)
            assert call(binary, 'frames', track, QUERY+bytes(4)+QUERY, path) == expected+frame+expected
    print(f'MKV Colour: {len(good)} AVC/HEVC cases, {len(bad)} invalid inputs, '
          '2 PCM track selections and subtitle offsets passed')


if __name__ == '__main__':
    import sys
    check_mkv_color(Path(sys.argv[1]).resolve())
