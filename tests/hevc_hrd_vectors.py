"""Offline HEVC HRD regression. Run with a Rust host or Rattle executable.

See hevc_hrd_generate.py for x265 input, trace_headers and FFmpeg 7.1
reference decoding. Synthetic tails below exercise syntax only, without
claiming buffer conformance or changing the original SEI messages.
"""
from hashlib import sha256
from pathlib import Path
import struct
import tempfile

from avc_vectors import FIXTURES, request
from mkv_vectors import HEADER, ENTRY


FOLDER = FIXTURES/'hevc_hrd'
COLOR = 0xfffffffe
CASES = (
    ('main.mp4', 6, (0, 1, 1, 1), '9cfa36444856a6936a2a689ade25c21d6eeb0750ca22ed5d7f8b4e6dcbd255b4'),
    ('main10.mp4', 7, (0, 9, 16, 9), 'b1a6bcf965b493dfb9a57526facce044c210bf9d9ad176dc60a1b7e20b1440ea'),
)


def _sequence(binary, name, codec, color, digest):
    path = FOLDER/name
    info = request(binary, 'probe', path)
    assert HEADER.unpack(info) == (b'RPV1', 160, 96, codec, 48000, 0, 24, 12288, 12288)
    video = request(binary, 'video', path, b'q')
    assert video[:HEADER.size] == info and len(video) == HEADER.size + 24*ENTRY.size + 16
    for i, (pts, pos, size) in enumerate(ENTRY.iter_unpack(video[HEADER.size:-16])):
        assert pts == 512*i and 6 < size <= path.stat().st_size-pos
    order = [COLOR, *range(24), 0, 13, COLOR, 11, 23, 2]
    raw = request(binary, 'frames', path, struct.pack(f'<{len(order)}I', *order))
    pos = 0
    frames = []
    for index in order:
        n = 4 if index == COLOR else 160*96*3//(2 if codec == 6 else 1)
        assert struct.unpack_from('<II', raw, pos) == (index, n)
        data = raw[pos+8:pos+8+n]
        if index == COLOR:
            assert data == bytes(color)
        elif index == len(frames):
            frames.append(data)
        else:
            assert data == frames[index], (name, index)
        pos += 8+n
    assert pos == len(raw) and sha256(b''.join(frames)).hexdigest() == digest, name
    return struct.pack('<II', 0, len(frames[0])) + frames[0]


def _ue(value):
    code = f'{value+1:b}'
    return '0'*(len(code)-1) + code


def _tail(raw, kind, offset, tail, seven=False):
    # These clips have a single track and moov after mdat. Only the NAL
    # length and the enclosing box sizes change, never chunk positions.
    data = bytearray(raw)
    boxes = []
    pos = data.index(b'mdat')
    for name in b'moov trak mdia minf stbl stsd hvc1 hvcC'.split():
        pos = data.index(name, pos+4)
        boxes.append(pos-4)
    start = data.index(bytes((2*kind, 1)), pos+4)
    length = struct.unpack_from('>H', data, start-2)[0]
    nal = data[start:start+length].replace(b'\0\0\3', b'\0\0')
    bits = ''.join(f'{byte:08b}' for byte in nal)
    assert bits[offset] == ('1' if kind == 33 else '0')
    if seven:
        # Set vps_max_sub_layers_minus1 to 6, insert 16 zero profile/level
        # flags and reserved bits. Signal only the highest ordering tuple.
        assert kind == 32 and bits[28:31] == '000' and bits[144] == '1'
        bits = bits[:28]+'110'+bits[31:144]+'0'*16+'0'+bits[145:offset]+tail
    else:
        bits = bits[:offset] + tail
    bits += '0'*(-len(bits) % 8)
    escaped = bytearray()
    for i in range(0, len(bits), 8):
        byte = int(bits[i:i+8], 2)
        if byte <= 3 and escaped.endswith(b'\0\0'):
            escaped.append(3)
        escaped.append(byte)
    for box in boxes:
        size = struct.unpack_from('>I', data, box)[0]
        assert box+size >= start+length
        struct.pack_into('>I', data, box, size+len(escaped)-length)
    data[start-2:start+length] = struct.pack('>H', len(escaped)) + escaped
    return data


def _syntax(binary, first):
    main, ten = [(FOLDER/c[0]).read_bytes() for c in CASES]
    # Offsets from trace_headers include the two-byte NAL header.
    def sps(hrd, end='001', two=False):
        # restriction_flag, extension_present_flag, rbsp_stop_one_bit
        return _tail(ten if two else main, 33, 341 if two else 308, '1'+hrd+end)

    def vps(records, end='01', seven=False):
        timing = '1'+f'{1:032b}{24:032b}'+'0'
        return _tail(main, 32, 165, timing+records+end, seven)

    # Common flags, scales and three delay lengths. Use nonzero DU fields.
    lengths = '10011'+'00111'+'00101'
    nal = '100'+'00000011'+lengths
    vcl = '010'+'00000011'+lengths
    both_du = '111'+'00000001'+'00100'+'1'+'01000'+'000000110001'+lengths
    entry = _ue(3124)*2+'0'
    du = _ue(5)+_ue(6)+_ue(2)+_ue(3)+'1'
    fixed = '111'+entry  # general = 1, duration_minus1 = count_minus1 = 0
    low = '001'+entry   # low-delay infers exactly one CPB
    assert sps(nal+fixed) == main and sps(nal+fixed*2, two=True) == ten
    limit = '01'+_ue(2047)+_ue(31)+''.join(_ue(i)+_ue(32-i)+'0' for i in range(32))
    record = _ue(1)+_ue(0)+nal+fixed
    full = '11'+_ue(31)+du*64
    maximum = _ue(1)+_ue(0)+both_du+full*7
    valid = {
        'VPS zero': vps(_ue(0)),
        'VPS one': vps(record),
        'VPS 7 sublayers, 448 entries': vps(maximum, seven=True),
        'timing only': sps('00'+'001'),
        'largest ue(v)': sps(nal+'111'+_ue(4294967294)*2+'0'),
        'VCL low delay': sps(vcl+low),
        'NAL + VCL sub-picture': sps(both_du+'000'+_ue(1)+du*4),
        'explicit fixed rate, max duration and count': sps(nal+limit),
        'bitstream restriction follows HRD': sps(nal+fixed, '1111'+_ue(0)*5+'01'),
    }
    invalid = {
        'VPS count': vps(_ue(2)+record[len(_ue(1)):]+_ue(0)+'1'+nal+fixed),
        'VPS layer set': vps(_ue(1)+_ue(1)+nal+fixed),
        'VPS truncated': vps(_ue(1)+_ue(0)+nal+fixed[:-8], ''),
        'VPS extension': vps(record, '11'),
        'last DU truncated': vps(maximum[:-6], '', seven=True),
        'missing common lengths': sps(nal[:-7], ''),
        'missing DU parameters': sps(both_du[:12], ''),
        'missing VCL entry': sps(both_du+'111'+du, ''),
        'missing second sublayer': sps(nal+fixed, two=True),
        'duration 2048': sps(nal+'1'+_ue(2048)+'1'+entry),
        '33 CPBs': sps(nal+'11'+_ue(32)+entry*33),
        'overlong Golomb': sps(nal+'111'+'0'*32+'1'+'0'*32+_ue(1)+'0'),
        'truncated CPB size': sps(nal+'111'+_ue(5)+'0001', ''),
        'missing stop bit': sps(nal+fixed, '000'),
        'SPS extension': sps(nal+fixed, '011'),
        'extra byte': sps(nal+fixed, '001'+'0'*8),
    }
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/'hrd.mp4'
        path.write_bytes(sps(vcl+low+fixed, two=True))
        assert request(binary, 'frames', path, bytes(4)) == first[1], 'two different sublayers'
        for name, data in valid.items():
            path.write_bytes(data)
            assert request(binary, 'frames', path, bytes(4)) == first[0], name
        for name, data in invalid.items():
            path.write_bytes(data)
            assert not request(binary, 'probe', path, success=False), name
    return len(valid)+1, len(invalid)


def check_hevc_hrd(binary):
    first = [_sequence(binary, *case) for case in CASES]
    good, bad = _syntax(binary, first)
    print(f'HEVC HRD: 48 exact frames, 10 seeks, 4 color queries, {good} syntax variants, {bad} rejected')


if __name__ == '__main__':
    import sys
    check_hevc_hrd(Path(sys.argv[1]).resolve())
