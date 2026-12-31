"""Structural HEVC slice failures, using only the bundled MP4 fixtures.

Bit offsets refer to the two-byte NAL header's first bit, as reported by
FFmpeg 7.1 trace_headers. All edited header fields precede any escape bytes.
"""
from hashlib import sha256
from pathlib import Path
import struct
import tempfile

from avc_vectors import FIXTURES, request


FOLDER = FIXTURES/'hevc-slices'


def _keys(*indices):
    return struct.pack(f'<{len(indices)}I', *indices)


def _field(nal, start, width, before, after):
    """Replace a known fixed-width field and verify the fixture first."""
    n = (start+width+7)//8
    shift = 8*n-start-width
    mask = (1 << width)-1
    word = int.from_bytes(nal[:n], 'big')
    assert b'\0\0\x03' not in nal[:n] and (word >> shift) & mask == before
    assert 0 <= after <= mask and after != before
    return (word ^ ((before ^ after) << shift)).to_bytes(n, 'big')+nal[n:]


class Picture:
    """A single-chunk fixture, with the moov after mdat and 4-byte NAL lengths."""
    def __init__(self, name, decode_index):
        self.path = FOLDER/(name+'.mp4')
        self.raw = data = self.path.read_bytes()
        mdat = data.index(b'mdat')-4
        moov = data.index(b'moov', mdat)-4
        assert struct.unpack_from('>I', data, mdat)[0] == moov-mdat
        assert struct.unpack_from('>3I', data, data.index(b'stco', moov)+4) == (0, 1, mdat+8)
        stsz = data.index(b'stsz', moov)
        assert struct.unpack_from('>3I', data, stsz+4) == (0, 0, 24)
        sizes = struct.unpack_from('>24I', data, stsz+16)
        assert mdat+8+sum(sizes) == moov
        self.mdat, self.size_field = mdat, stsz+16+decode_index*4
        self.start = pos = mdat+8+sum(sizes[:decode_index])
        self.end = pos+sizes[decode_index]
        self.units = []
        while pos < self.end:
            n, = struct.unpack_from('>I', data, pos)
            pos += 4
            assert 3 <= n <= self.end-pos and data[pos] >> 1 < 32
            self.units.append(data[pos:pos+n])
            pos += n

    def replace(self, units):
        # Resize both the mdat and the sample table entry. None of the tested
        # failures should come from an impossible MP4 offset or short read.
        packet = b''.join(struct.pack('>I', len(nal))+nal for nal in units)
        data = bytearray(self.raw)
        length, = struct.unpack_from('>I', data, self.mdat)
        struct.pack_into('>I', data, self.mdat, length+len(packet)-(self.end-self.start))
        struct.pack_into('>I', data, self.size_field, len(packet))
        data[self.start:self.end] = packet
        return data


def _first_picture_cases():
    # Four independent slices covering one 5-CTU row each. Addresses are
    # 0, 5, 10, 15, encoded in 5 bits except for the implicit first address.
    four = Picture('filter', 0)
    a, b, c, d = four.units
    yield 'no VCL, only a filler NAL', four, [b'\x4c\x01\x80']
    yield 'missing first', four, [b, c, d]
    yield 'missing middle', four, [a, c, d]
    yield 'missing last', four, [a, b, c]
    yield 'five slices in four rows', four, [a, b, c, d, d]
    yield 'repeated first flag', four, [a, _field(b, 16, 1, 0, 1), c, d]
    yield 'absent first flag', four, [_field(a, 16, 1, 1, 0), b, c, d]
    yield 'reverse middle rows', four, [a, c, b, d]
    for label, addr in [('zero address', 0), ('mid-row address', 6),
                        ('duplicate address', 10), ('past last CTU', 20)]:
        yield label, four, [a, _field(b, 19, 5, 5, addr), c, d]
    for label, bit, width, before, after in (
            ('forbidden bit', 0, 1, 0, 1),
            ('mismatched IDR kind', 1, 6, 20, 19),
            ('nonzero layer', 7, 6, 0, 1),
            ('zero temporal ID plus one', 13, 3, 1, 0),
            ('mismatched temporal ID', 13, 3, 1, 2),
            ('different no_output_of_prior_pics', 17, 1, 0, 1),
            ('unknown PPS 1 instead of 0', 18, 3, 5, 2),
            ('IDR with P slice', 24, 3, 3, 2),
            ('missing alignment marker', 33, 1, 1, 0),
            ('nonzero alignment padding', 39, 1, 0, 1)):
        yield label, four, [a, b, c, _field(d, bit, width, before, after)]
    yield 'empty final NAL', four, [a, b, c, b'']
    yield 'no slice header', four, [a, b, c, d[:2]]
    yield 'truncated header', four, [a, b, c, d[:3]]
    yield 'short CABAC init', four, [a, b, c, d[:6]]
    yield 'truncated last slice', four, [a, b, c, d[:-1]]
    yield 'incomplete zero word', four, [a, b, c, d+b'\0']
    yield 'nonzero zero word', four, [a, b, c, d+b'\0\x04']

    # 10 CTUs per row, two independent slices with three WPP rows each.
    two = Picture('p', 0)
    a, b = two.units
    yield 'too few rows before second slice', two, [a, _field(b, 19, 6, 30, 20)]
    yield 'too many rows before second slice', two, [a, _field(b, 19, 6, 30, 40)]
    # Rebuild the first slice's WPP syntax after bit 25. Drop the second
    # entry, retaining offset_len_minus1, a valid alignment and all CABAC bytes.
    assert a[:8] == bytes.fromhex('28 01 ad b1 74 31 87 c0')
    fields = f'{int.from_bytes(a[:8], "big"):064b}'
    assert fields[25:28] == '011' and fields[57:] == '1000000'
    short = fields[:25]+'010'+fields[28:46]+'10'
    yield 'one WPP entry instead of two', two, [int(short, 2).to_bytes(6, 'big')+a[8:], b]
    # ue(3) = 00100 exceeds rows left after address 30 (3 rows).
    yield 'WPP count exceeds remaining rows', two, [a, _field(b, 31, 5, 12, 4)]
    # ue(32) = 00000100001 means a forbidden 33-bit entry offset width.
    yield 'WPP offset wider than 32 bits', two, [_field(a, 28, 11, 186, 33), b]
    for label, bit, before, after in (
            ('one-byte substream', 35, 1292, 0),
            ('first row cut one byte early', 35, 1292, 1291),
            ('first row cut one byte late', 35, 1292, 1293),
            ('second offset exceeds NAL', 46, 783, 2047),
            ('one byte left for last row', 46, 783, len(a)-8-1293-2)):
        yield label, two, [_field(a, bit, 11, before, after), b]
    yield 'truncated second WPP entry', two, [a, b[:7]]
    yield 'last row misaligned', two, [a, _field(b, 61, 1, 1, 0)]


def check_slice_invalid(binary):
    rejected = 0
    headers = {}
    with tempfile.TemporaryDirectory() as tmp:
        bad = Path(tmp)/'slices.mp4'

        def reject(label, pic, units, target=0, before=()):
            nonlocal rejected
            bad.write_bytes(pic.replace(units))
            if pic.path not in headers:
                headers[pic.path] = request(binary, 'probe', pic.path)
            assert request(binary, 'probe', bad) == headers[pic.path], (label, 'unexpected demux error')
            # The following 0 request must not run after a decode failure.
            prior = request(binary, 'frames', pic.path, _keys(*before)) if before else b''
            try:
                result = request(binary, 'frames', bad, _keys(*before, target, 0), success=False)
            except AssertionError as error:
                raise AssertionError(f'{pic.path.name} {label}: {error}') from error
            assert result == prior, (label, 'partial output', len(result), len(prior))
            rejected += 1

        # The unmodified originals must actually reach frame 0. Otherwise a
        # regression rejecting all slices would also pass the negative checks.
        for name in ('p', 'filter'):
            clip = Picture(name, 0)
            assert clip.replace(clip.units) == clip.raw
            good = request(binary, 'frames', clip.path, _keys(0))
            # A complete cabac_zero_word may follow the last substream.
            *rest, last = clip.units
            bad.write_bytes(clip.replace(rest+[last+b'\0\0']))
            assert good and request(binary, 'frames', bad, _keys(0)) == good
        for label, pic, units in _first_picture_cases():
            reject(label, pic, units)

        # Second slice of POC 1, in a closed P-only sequence.
        p = Picture('p', 1)
        a, b = p.units
        for label, bit, width, before, after in (
                ('P slice POC mismatch', 27, 8, 1, 2),
                ('missing SPS reference set', 35, 1, 0, 1),
                ('no active references', 41, 1, 1, 0),
                ('illegal merge count', 43, 5, 4, 6)):
            reject(label, p, [a, _field(b, bit, width, before, after)], 1, (0,))
        # Replace num_ref_idx_active_override_flag=0 by 1 and ue(1), giving
        # two active L0 references only in the second slice. The extra three
        # bits fit inside the existing byte-alignment padding.
        assert b[:11] == bytes.fromhex('02 01 5e 40 25 c4 23 14 42 46 90')
        fields = f'{int.from_bytes(b[:11], "big"):088b}'
        assert fields[42] == '0' and fields[83:] == '10000'
        changed = fields[:42]+'1010'+fields[43:84]+'0'
        alternate = int(changed, 2).to_bytes(11, 'big')+b[11:]
        reject('inconsistent L0 active count', p, [a, alternate], 1, (0,))
        # POC 4's second slice names a different negative reference with
        # the same ue(v) width. The B-frame stream stores POC 4 right after 0.
        pred = Picture('b', 1)
        a, b = pred.units
        reject('different RPS', pred, [a, _field(b, 40, 5, 4, 5)], 4, (0,))
        ten = Picture('p10', 1)
        a, b, c = ten.units
        reject('last P slice truncated', ten, [a, b, c[:-1]], 1, (0, 0))
        # A cold seek to the next IDR must not traverse the damaged first GOP.
        keys = _keys(12, 13, 12, 0)
        assert request(binary, 'frames', bad, keys) == request(binary, 'frames', ten.path, keys)

        # Decode slot 9 is CRA 12 and slot 10 is RASL_R 10. Starting at
        # CRA skips the earlier display frames, but validates NAL framing.
        for name in ('open', 'open10'):
            rasl = Picture(name, 10)
            *rest, last = rasl.units
            assert all(n[0] >> 1 == 9 for n in rasl.units)
            reject('RASL slice kind mismatch', rasl, rest+[_field(last, 1, 6, 9, 8)], 13, (12,))
            reject('RASL damaged tail on backward seek', rasl, rest+[last[:-1]], 10, (12,))
            keys = _keys(12, 13, 16)
            assert request(binary, 'frames', bad, keys) == request(binary, 'frames', rasl.path, keys)

    # A pre-multislice one-slice WPP stream still decodes byte-for-byte.
    sample = FIXTURES/'hevc/p-wpp.mp4'
    reply = request(binary, 'frames', sample, _keys(0, 1, 0))
    stride = 8+320*192*3//2
    assert len(reply) == 3*stride and reply[:stride] == reply[2*stride:]
    digest = sha256(reply[8:stride]+reply[stride+8:2*stride]).hexdigest()
    assert digest == 'b2ea7a7394015f07e2ceea031111f24da4b8048b3ba22f299f76382aec0cfb99'
    print(f'HEVC slices: {rejected} structural failures, IDR/RASL seek isolation and single-slice WPP passed')


if __name__ == '__main__':
    import sys
    check_slice_invalid(Path(sys.argv[1]).resolve())
