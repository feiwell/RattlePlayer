"""Fixed AVC display-order regression. No external codec or sound device used."""
from hashlib import sha256
from pathlib import Path
import struct
import tempfile

from avc_vectors import FIXTURES, request


# 24 progressive I420 reference frames from a separate decoder, in PTS order.
REFERENCES = {
    'main-i': 'e620648bfaefd7c620508911c60c9c4734e648679b9a4a9f166d70df554d878b',
    'main-p': '6f0c66ffa736f492332c50e2377fdfeac59989d1d41da3ad78906af1b924c4e2',
    'main-ref': '266e76a6e9a492d78efcb35e312da42057273848f6b4797a4d5867a2b8001c1c',
    'cavlc-b': '3ea0a6a0b43cdcd70ec8e0ccff39e5bb1e703f9fef2b05260ecc7d8fce11fb62',
    'main-b': '54c240547ee709b8dd75818a12402e5bf6dca4f14de8bcfb68fb0302e23ecc93',
    'high-p': '2810713c6db71db212dae69bd337a9069be0aef16096f98c2c3b6a05b86a9386',
    'high-b': '05f38e10da2d62de46a6d8b73f7b85ba4072b9552d5f7eae008063a34e1a7f6b',
    'high-pyramid': '32e0481e334a41a394a6e629ab6dc8897e65727d2ef7e20889ac0a67a266d4fd',
    'high-default': 'e13de8eead63717ae590cec7636f24e81292806b6df226b3351da077875203a7',
    'main-signed': '54c240547ee709b8dd75818a12402e5bf6dca4f14de8bcfb68fb0302e23ecc93',
    'main-temporal': '65674a363cdea4e07684b8999a1bb82cdadd4f5c140534cd6f04de2de16cc9b0',
    'main-weight': '94039f07f3bcb27daf4ab5acaeb755a041131796c0971ae6b57a8274e2942b9c',
    'high-cavlc': '811bbff7b7e987fee3f62a4a933eaebdd3b8d25043b871818e085bd0b1627548',
}
MULTI = {
    'baseline-rows': 'b415f7148a2f7f3f56fc101e447e3cd812b72ffefd11d1cb02ab44ddcd77fd13',
    'main-rows': '26cd6fd87ee64e7480fcff678ddc12dbb3bf3317c30af55bd2eb949f0e0d9b09',
    'high-cavlc-mbs': '0d5d4d8b87b53fa916b63e87c864665e8797e6e3f232b21c3ab83e434a4e3d64',
    'high-cabac-mbs': 'eb16a1d100ee175cc2574cb4efeae6817be89abfd15cb25d169f86212055111d',
    'high-threads': '36a1f809e2271888d246d31e48377671fe9d1f7bb8fb56a81907fb3b896e1590',
    'baseline-mbs': 'ad4341f5fe58c44d73975d2066aeeef8f67a27f88d77984f69d55935f127bc11',
}


def pictures(binary, path, order):
    keys = struct.pack(f'<{len(order)}I', *order)
    reply = request(binary, 'frames', path, keys)
    size = 160 * 96 * 3 // 2
    assert len(reply) == len(order)*(size+8), path
    for i, displayed in enumerate(order):
        pos = i*(size+8)
        assert struct.unpack_from('<II', reply, pos) == (displayed, size)
        yield reply[pos+8:pos+8+size]


def slice_boundaries(binary, folder):
    # Preserve the MP4 sample sizes: omit a slice by substituting filler data.
    # The fixtures have 4-byte NAL lengths and an SEI preceding the first IDR.
    def split(name, count):
        movie = FIXTURES/(name+'.mp4')
        data = movie.read_bytes()
        _, start, size = struct.unpack_from('<QQI', request(binary, 'video', movie, b'q'), 44)
        pos = start
        units = []
        while pos < start+size:
            length = struct.unpack_from('>I', data, pos)[0]
            units.append(data[pos+4:pos+4+length])
            pos += length+4
        assert pos == start+size and len(units) == count+1 and units[0][0] == 6
        assert all(nal[0] & 31 == 5 for nal in units[1:])
        return data[:start], units, data[pos:]

    def filler(length):
        assert length >= 2
        return b'\x0c' + b'\xff'*(length-2) + b'\x80'

    def write(label, replacement):
        sample = b''.join(struct.pack('>I', len(unit))+unit for unit in replacement)
        assert len(sample) == sum(4+len(unit) for unit in units)
        path = folder/(label+'.mp4')
        path.write_bytes(prefix+sample+suffix)
        return path

    def reject(label, replacement):
        path = write(label, replacement)
        assert not request(binary, 'frames', path, bytes(4), success=False), label

    prefix, units, suffix = split('baseline-rows', 3)
    reject('cavlc-missing-tail', [*units[:-1], filler(len(units[-1]))])
    prefix, units, suffix = split('high-cabac-mbs', 9)
    second, third = units[2:4]
    reject('cabac-missing-middle', [*units[:2], filler(len(second)), *units[3:]])
    reject('cabac-missing-tail', [*units[:-1], filler(len(units[-1]))])
    reject('out-of-order', [*units[:2], third, second, *units[4:]])
    reject('duplicate', [*units[:3], second, filler(len(third)-len(second)-4), *units[4:]])

    # Fixed second IDR slice: first_mb=7, idr_pic_id=0, POC=0, deblock=0,
    # both offsets zero. Bits 43..47 are alignment ones before the CABAC data.
    assert second[:6] == bytes.fromhex('6510221006ff')
    for label, header in [('gap', '6512221006ff'), ('overlap', '653888401bff'),
                          ('other-poc', '6510221106ff'), ('other-idr', '6510220801bf')]:
        reject(label, [*units[:2], bytes.fromhex(header)+second[6:], *units[3:]])

    # Original FFmpeg reference decoder, first picture only. Alter just the
    # second slice's filter syntax, consuming alignment bits, not payload bits.
    for byte, expected in [
        (0x7f, '8912f380a648584561382e0f41ba7a7a6fce80e96fe96828247637d640ca607e'),  # idc 2
        (0x5f, '0277f4687cc2dcad406a9a9fd4c49f072f85d68bc808bd185add38e9f674fc27'),  # idc 1
        (0xaf, '3598cc962371263a09f3e4160778f060d8ed9df0bef1dbcdfa7fffd84e315aeb'),  # alpha_div2 +1
    ]:
        changed = second[:5]+bytes([byte])+second[6:]
        path = write(f'filter-{byte:02x}', [*units[:2], changed, *units[3:]])
        assert sha256(next(pictures(binary, path, [0]))).hexdigest() == expected, path


def check_profiles(binary):
    seeks = [23, 1, 10, 12, 11, 13, 0, 5, 2, 20, 3, 3]
    for name, expected in (REFERENCES | MULTI).items():
        path = FIXTURES/(name+'.mp4')
        data = request(binary, 'video', path, b'q')
        magic, w, h, codec, rate, channels, count, scale, duration = struct.unpack_from('<4sIIIIIIQQ', data)
        assert (magic, w, h, codec, rate, channels, count) == (b'RPV2', 160, 96, 5, 48000, 2, 24)
        assert scale == duration and len(data) == 44 + 20*count + 16
        entries = list(struct.iter_unpack('<QQI', data[44:-16]))
        assert all(pts*24 == i*scale for i,(pts, _, _) in enumerate(entries)), name
        offsets = [off for _,off,_ in entries]
        # These fixtures were written in DTS order; B tracks must be reordered.
        reordered = not name.startswith('baseline-') and name not in ('main-i', 'main-p', 'main-ref', 'high-p')
        assert (offsets != sorted(offsets)) == reordered, name
        linear = list(pictures(binary, path, list(range(count))))
        assert sha256(b''.join(linear)).hexdigest() == expected, f'{name}: YUV reference differs'
        random = list(pictures(binary, path, seeks))
        assert random == [linear[i] for i in seeks], f'{name}: seek recovery differs'

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/'malformed.mp4'
        data = (FIXTURES/'high-b.mp4').read_bytes()
        ctts = data.index(b'ctts')
        avcc = data.index(b'avcC')
        for at, value in [(ctts+4, b'\x02'), (ctts+12, bytes(4)), (ctts+12, b'\xff'*4),
                          (ctts+16, b'\xff'*4), (avcc+5, b'\x6e'), (avcc+10, b'\xff\xff')]:
            path.write_bytes(data[:at]+value+data[at+len(value):])
            request(binary, 'probe', path, success=False)
        slice_boundaries(binary, Path(folder))
    print(f'AVC Main/High: {len(REFERENCES)*24} exact frames, {len(REFERENCES)*len(seeks)} seeks, 6 malformed headers rejected')
    print(f'AVC multi-slice: {len(MULTI)*24} exact frames, {len(MULTI)*len(seeks)} seeks, 3 filter variants, 9 invalid cases rejected')


if __name__ == '__main__':
    import sys
    check_profiles(Path(sys.argv[1]).resolve())
