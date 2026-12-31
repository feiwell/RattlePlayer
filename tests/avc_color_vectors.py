"""Offline AVC VUI checks. See avc_color_generate.py for the libx264 inputs.

SHA-256 covers the native FFmpeg 7.1 decoder's concatenated 8-bit Y, U, V
planes in display order, without range conversion or frame duplication.
"""
from hashlib import sha256
from pathlib import Path
import struct

from avc_vectors import FIXTURES, request
from color_vectors import COLOR, QUERY
from mkv_vectors import ENTRY, HEADER, STATUS


FOLDER = FIXTURES/'avc-color'
SIZE = 384*216*3//2
CASES = (
    ('AVC-709-Full.mp4', 48, (1, 1, 1, 1),
     'c728a7854f184b8c93cc21cec6373a9887faef20e38e0f8d39bddb7292048697'),
    ('AVC-709-Limited.mkv', 48, (0, 1, 1, 1),
     '4d81ec0be8be860d89998e4ca342b0d73b07fc71c03859d7b58c25e522c81c67'),
    ('AVC-Untagged.mp4', 24, (0, 2, 2, 2),
     '176c0a104df357b42b22149276bff09a6e04b941acebe31e183fc44d5c2b44be'),
    # SPS full 1/13/6 overrides the MP4 nclx limited 6/6/1 in every field.
    ('AVC-Conflict.mp4', 24, (1, 1, 13, 6),
     '89654902e42994d079dc9564907a0d028c279803d29222766bdcffe9a30b5189'),
)


def timeline(binary, path, count):
    mkv = path.suffix == '.mkv'
    scale = 1000000 if mkv else 12288
    header = HEADER.pack(b'RPV1', 384, 216, 5, 48000, 0, count, scale, scale*count//24)
    assert request(binary, 'probe', path) == header, path
    data = request(binary, 'video', path, b'q')
    end = HEADER.size + count*ENTRY.size
    assert data[:HEADER.size] == header, path
    assert data[end:] == STATUS.pack(0, count*48000//24, 48000, 0, 100, 0), path
    # Matroska rounds each PTS to milliseconds before the core reports µs.
    file_size = path.stat().st_size
    for i, (pts, offset, size) in enumerate(ENTRY.iter_unpack(data[HEADER.size:end])):
        expected = round(i*1000/24)*1000 if mkv else i*scale//24
        assert pts == expected, (path.name, i, pts, expected)
        assert size > 0 and offset+size <= file_size, (path.name, i, offset, size)


def sequence(binary, name, count, tags, digest):
    path = FOLDER/name
    timeline(binary, path, count)
    # Query before decoding, between B frames, after a cold backward seek,
    # and after traversing both sides of the IDR at display index 12.
    order = [COLOR, 0, 1, COLOR, *range(2, count), 2, COLOR, 12, 11, count-1, 0, COLOR]
    keys = struct.pack(f'<{len(order)+1}I', *order, 0xffffffff)
    raw = memoryview(request(binary, 'frames', path, keys))
    color = struct.pack('<II4B', COLOR, 4, *tags)
    decoded = sha256()
    frames = []
    pos = 0
    for index in order:
        if index == COLOR:
            assert raw[pos:pos+12] == color, (name, 'colour', pos, bytes(raw[pos:pos+12]))
            pos += 12
            continue
        assert struct.unpack_from('<II', raw, pos) == (index, SIZE), (name, index)
        payload = raw[pos+8:pos+8+SIZE]
        assert len(payload) == SIZE, (name, index)
        if len(frames) < count:
            assert index == len(frames)
            decoded.update(payload)
            frames.append(payload)
        else:
            assert payload == frames[index], (name, 'seek', index)
        pos += 8+SIZE
    assert pos == len(raw) and len(frames) == count, name
    assert decoded.hexdigest() == digest, (name, 'I420 differs from FFmpeg')


def check_avc_color(binary):
    for case in CASES:
        sequence(binary, *case)
    path = FOLDER/'AVC-709-Full.mp4'
    for key in (QUERY[:3], struct.pack('<I', 48)):
        assert not request(binary, 'frames', path, key, success=False)
    total = sum(case[1] for case in CASES)
    print(f'AVC colour: {len(CASES)} streams, {total} exact frames, {5*len(CASES)} seeks, '
          f'{4*len(CASES)} queries and 2 invalid requests passed')


if __name__ == '__main__':
    import sys
    check_avc_color(Path(sys.argv[1]).resolve())
