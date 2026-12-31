"""EBML ID, size and parent bounds exercised through the actual movie parser."""
from pathlib import Path
import tempfile

from avc_vectors import FIXTURES, request
from mkv_color_vectors import _video
from mkv_vectors import ENTRY, HEADER, _element as e, _uint, _vint


SEGMENT = _uint(0x18538067)


def _size(width, size=None):
    marker = 1 << (7*width)
    if size is None:
        size = marker-1
    assert 0 <= size < marker
    return (marker | size).to_bytes(width, 'big')


def check_ebml_bounds(binary):
    # The IDR in this video begins in the first mdat. All variants share it.
    track, dims, picture = _video('Twilight-Slices.mp4', 7600, 480, 270)
    header = e(0x1a45dfa3, e(0x4282, b'matroska')+e(0x4287, 4)+e(0x4285, 2))
    info = e(0x1549a966, e(0x2ad7b1, 1000000)+e(0x4d80, b'test')+e(0x5741, b'test'))
    tracks = e(0x1654ae6b, e(0xae, track+e(0xe0, dims)))
    content = e(0xe7, 0)+picture

    def movie(*, before=b'', tail=b'', size=None):
        body = before+info+tracks+e(0x1f43b675, content+tail)
        return header+SEGMENT+(_vint(len(body)) if size is None else size)+body

    plain = movie()
    # First and last representable IDs for each width. 0x80 is specifically
    # legal in Matroska. IDs may not be overlong, unlike element sizes.
    ids = (0x80, 0xfe, 0x407f, 0x7ffe, 0x203fff, 0x3ffffe, 0x101fffff, 0x1ffffffe)
    valid = [plain, movie(before=b''.join(e(tag, b'') for tag in ids))]
    invalid = [movie(before=data) for data in
               (b'\0', b'\xec\0', b'\xec\xff', b'\x18\x53\x80\x67\x80',
                b'\x40\x7e\x80', b'\x20\x3f\xfe\x80', b'\x10\x1f\xff\xfe\x80',
                b'\x08\x10\x00\x00\x00\x80')]
    for width in range(1, 9):
        valid.append(movie(size=_size(width)))
        valid.append(movie(tail=b'\xec'+_size(width, 2)+b'ab'))
        invalid.append(movie(tail=b'\xec'+_size(width, 3)+b'ab'))
        invalid.append(movie(tail=b'\xec'+_size(width)))
        # Its enclosing Cluster also ends at EOF. A test on offsets alone
        # cannot distinguish this nested Segment from the true root.
        invalid.append(movie(tail=SEGMENT+_size(width)))
        invalid.append(movie(tail=b'\xec'+_size(width, 0)[:-1]))
        invalid.append(movie(tail=_size(width)+b'\x80'))
    invalid += [movie(tail=SEGMENT+b'\x80'), movie(size=b'\x80'),
                movie(size=_size(8, (1 << 56)-2)), plain[:-1], plain+b'\0',
                movie(tail=b'\xec'+_size(8, (1 << 56)-2))]

    # Overrun the Video element by one byte *inside* a valid file.
    truncated = e(0xe0, dims+b'\xec\x81')
    bad_tracks = e(0x1654ae6b, e(0xae, track+truncated)+e(0xec, b'padding'))
    invalid.append(header+SEGMENT+b'\xff'+info+bad_tracks+e(0x1f43b675, content))

    # Cross the reader's 64 KiB cache edge halfway through an 8-byte VINT.
    offset = 65532-len(header)-len(SEGMENT)-1-1
    filler = e(0xec, bytes(offset-4))
    assert len(filler) == offset
    cross = movie(before=filler+b'\xec'+_size(8, 0), size=b'\xff')
    assert cross[65532:65540] == _size(8, 0)
    valid.append(cross)

    frame = request(binary, 'frames', FIXTURES/'Twilight-Slices.mp4', bytes(4))
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)/'bounds.mkv'
        for i, raw in enumerate(valid):
            path.write_bytes(raw)
            reply = request(binary, 'video', path, b'q')
            assert HEADER.unpack_from(reply) == (b'RPV1', 480, 270, 5, 48000, 0, 1, 1000000, 100000), i
            pts, offset, size = ENTRY.unpack_from(reply, HEADER.size)
            assert (pts, size) == (0, 7600) and raw[offset:offset+size] == picture[-7600:], i
            assert request(binary, 'frames', path, bytes(4)) == frame, i
        for i, raw in enumerate(invalid):
            path.write_bytes(raw)
            assert not request(binary, 'probe', path, success=False), i
    print(f'EBML bounds: {len(valid)} exact frames and {len(invalid)} invalid inputs passed')


if __name__ == '__main__':
    import sys
    check_ebml_bounds(Path(sys.argv[1]).resolve())
