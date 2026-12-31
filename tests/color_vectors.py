"""HEVC SPS colour queries. Reference planes and trace_headers from FFmpeg 7.1.

See color_generate.py for the original synthetic signals. The PQ and HLG
fixtures intentionally use identical code values with different transfer tags.
"""
from hashlib import sha256
from pathlib import Path
import struct
import tempfile

from avc_vectors import FIXTURES, request
from mkv_vectors import HEADER


FOLDER = FIXTURES/'color'
COLOR = 0xfffffffe
QUERY = struct.pack('<I', COLOR)
HDR = '51c8598ff02b542a8043a31851f3fabcd244b9a37401d76d1a30b7f4fc520f0c'
CASES = (
    ('limited709.mp4', (0, 1, 1, 1), '62e1ddb51b7605ed0a9aeb2fdb320b680dd362ebc54fc4e0a0f36b11f41fe628'),
    ('full709.mkv', (1, 1, 1, 1), '3e6e7485ab4f9b76879bc4edc36d28e07f599d27c2cdcfcfc45bf8248050b778'),
    ('full.mp4', (1, 2, 2, 2), '614a145ca6b4529cfb503dd84a83263edaa540132ade549c23fdad6a273d2acd'),
    ('Color-PQ.mp4', (0, 9, 16, 9), HDR),
    ('Color-HLG.mkv', (0, 9, 18, 9), HDR),
)


def sequence(binary, name, tags, digest):
    path = FOLDER/name
    codec, count = (7, 72) if tags[1] == 9 else (6, 24)
    size = 384*216*3//(1 if codec == 7 else 2)
    scale = 12288 if path.suffix == '.mp4' else 1000000
    assert HEADER.unpack(request(binary, 'probe', path)) == (
        b'RPV1', 384, 216, codec, 48000, 0, count, scale, scale*count//24)
    # Exercise a query both during sequential B-frame decoding and after a
    # backward seek across a GOP boundary that rebuilds the decoder.
    order = [COLOR, 0, 1, COLOR, *range(2, count), 2, COLOR, 13, 11, count-1, 0, COLOR]
    raw = memoryview(request(binary, 'frames', path, struct.pack(f'<{len(order)+1}I', *order, 0xffffffff)))
    pos = 0
    reference = []
    decoded = sha256()
    for number in order:
        length = 4 if number == COLOR else size
        assert struct.unpack_from('<II', raw, pos) == (number, length), (name, number)
        payload = raw[pos+8:pos+8+length]
        assert len(payload) == length
        if number == COLOR:
            assert payload == bytes(tags), (name, tuple(payload))
        elif number < len(reference):
            assert payload == reference[number], (name, 'seek', number)
        else:
            decoded.update(payload)
            reference.append(payload)
        pos += 8+length
    assert len(reference) == count and pos == len(raw)
    assert decoded.hexdigest() == digest, (name, 'planes differ from FFmpeg')
    return count


def optional_fields(binary):
    raw = (FOLDER/'full.mp4').read_bytes()
    box = raw.index(b'hvcC')-4
    end = box+struct.unpack_from('>I', raw, box)[0]
    sps = raw.index(b'\x42\x01', box, end)
    length = struct.unpack_from('>H', raw, sps-2)[0]
    # trace_headers puts vui_parameters_present_flag at bit 200 (25 bytes
    # plus 3 emulation-prevention bytes). Keep the parent MP4 sizes fixed.
    assert raw[sps+28:sps+30] == b'\x9b\x02'
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/'optional.mp4'
        for tail, valid in ((b'\x20', True),             # no VUI
                            (b'\x80\x08', True),         # no video signal type
                            (b'\x9b\x80', False),        # missing colour description
                            (b'\x9b\x84\x88', False)):   # incomplete transfer field
            new_length = 28+len(tail)
            cut = length-new_length
            path.write_bytes(raw[:box]+struct.pack('>I', end-box-cut)+raw[box+4:sps-2]
                             +struct.pack('>H', new_length)+raw[sps:sps+28]+tail+raw[sps+length:end]
                             +struct.pack('>I4s', cut, b'free')+bytes(cut-8)+raw[end:])
            reply = request(binary, 'frames', path, QUERY, success=valid)
            assert reply == (struct.pack('<II4B', COLOR, 4, 0, 2, 2, 2) if valid else b'')
        # Distinguish primaries from matrix and check that these come from
        # the SPS even if the MP4 colr box says something else. VUI colour
        # codes start at bit 213 (+3 emulation-prevention bytes).
        data = bytearray((FOLDER/'Color-PQ.mp4').read_bytes())
        pos = data.index(b'\x42\x01', data.index(b'hvcC'))+29
        assert data[pos:pos+4] == bytes.fromhex('a8 48 80 48')
        data[pos:pos+4] = bytes.fromhex('a8 08 68 30')  # 1, 13, 6
        path.write_bytes(data)
        assert request(binary, 'frames', path, QUERY) == struct.pack('<II4B', COLOR, 4, 0, 1, 13, 6)


def check_color(binary):
    total = sum(sequence(binary, *case) for case in CASES)
    optional_fields(binary)
    assert request(binary, 'frames', FIXTURES/'baseline.mp4', QUERY) == struct.pack('<II4B', COLOR, 4, 0, 2, 2, 2)
    assert not request(binary, 'frames', FOLDER/'full.mp4', struct.pack('<I', COLOR-1), success=False)
    assert not request(binary, 'frames', FOLDER/'full.mp4', QUERY[:3], success=False)
    print(f'HEVC colour: {len(CASES)} streams, {total} exact frames, {len(CASES)*5} seeks, '
          '2 omitted fields and 4 invalid inputs passed')


if __name__ == '__main__':
    import sys
    check_color(Path(sys.argv[1]).resolve())
