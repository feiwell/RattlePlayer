"""Offline HEVC tests: x265 4.0 synthetic streams, FFmpeg 8.1.4 I420 digests.

Use hevc_interop.py for optional encoder and independent decoder comparisons.
Default tests require neither an installed media library nor an audio device.
"""
from hashlib import sha256
from pathlib import Path
import struct
import tempfile

from avc_vectors import FIXTURES, request
from mkv_vectors import HEADER, ENTRY, _control


FOLDER = FIXTURES/'hevc'
DEMO = 'be21f86a01d4d94a15a7347ac962d225d0001c8e579731ff6f7cd0593594db37'
MATRIX = {
    'i': (128, 96, '27485897b32a9dfb3cba71d62497f555756658c67da7356da8f38a1af3b2bb77'),
    'p': (128, 96, 'dd1a63aea496038465fcdf76307e22aef024961f879c1b7e9a98b0b231523ed4'),
    'i-filter': (128, 96, '23aa56e72059b0c0359f3d37da662317380af147e67188ac7b1a30a7998c2536'),
    'p-filter': (128, 96, 'aee0a7259087465fee5dae9a5ca02c82e0a40c813d35f5a7f89406dc13853fe6'),
    'p-ctu16': (128, 96, '3cafef54e6f0fb86d3f6c3a22de37612704275fd6a30bbfd659e71afa81e8cc8'),
    'p-crop': (174, 98, 'f77c2a3d34a0fc6ca9b0c0f6735eac98848727c2e7a3612db0958d383e4bcef7'),
    'p-tu': (160, 112, '4342a56f666f826a5a856db7246ec5e0336baf15225c78e200f515101423777f'),
    'p-aq': (176, 100, '8255559dead97975b10d15697f219f3ff9a7fa24ed2f5e11865665d705d348dd'),
    'p-amp': (160, 112, '4c641e790239afaf8e8d4b122d08af614476921d46544c807d33da56e793b20e'),
    'p-hev1': (128, 96, 'dd1a63aea496038465fcdf76307e22aef024961f879c1b7e9a98b0b231523ed4'),
    'p-tmvp': (320, 192, '6365b2b205c64932170077eab8e2ed5aeb8b02dfb0759905fac3fce236d445a9'),
    'p-wpp': (320, 192, '444ad7d456c2e870e70aab3340284a34d3adda1297e8fce0a4992bd9a2b437d6'),
    'p-wpp-tmvp': (320, 192, 'e7f54f45b686038787375abd1d8431152b3d54ea9b4a02849f84ecb4d6bc1cfa'),
}


def frames(binary, path, width, height, count, expected):
    # Cross IDRs both ways, repeat one frame and finish on the last picture.
    order = [*range(count), 0, count//2+1, count//2-1, count//2, 1, 1, count-2, count-1]
    raw = request(binary, 'frames', path, struct.pack(f'<{len(order)}I', *order))
    stride = 8 + width*height*3//2
    assert len(raw) == stride*len(order), path
    data = memoryview(raw)
    digest = sha256()
    for step, index in enumerate(order):
        at = step*stride
        assert struct.unpack_from('<II', data, at) == (index, stride-8)
        if step < count:
            digest.update(data[at+8:at+stride])
        else:
            assert data[at:at+stride] == data[index*stride:(index+1)*stride], (path, 'seek', index)
    assert digest.hexdigest() == expected, (path, 'I420 differs from reference')


def demo(binary):
    # Both files contain the same HEVC and mono AAC payloads.
    original = None
    for ext in ('mp4', 'mkv'):
        path = FOLDER/('Twilight-HEVC.'+ext)
        info, entries, audio = _control(binary, path, 384000, (0, 192001, 1, 383039))
        assert info == request(binary, 'probe', path)
        scale = 12288 if ext == 'mp4' else 1000000
        assert HEADER.unpack(info) == (b'RPV2', 480, 270, 6, 48000, 1, 192, scale, 8*scale)
        data = path.read_bytes()
        samples = []
        for i, (pts, offset, size) in enumerate(entries):
            expected = i*512 if ext == 'mp4' else round(i*1000/24)*1000
            assert pts == expected and 0 < size <= len(data)-offset, (ext, i)
            samples.append(data[offset:offset+size])
        if original is None:
            assert any(audio)
            original = samples, audio
        else:
            assert (samples, audio) == original, 'remux lost packet order or AAC alignment'
        frames(binary, path, 480, 270, 192, DEMO)


def invalid(binary):
    path = FOLDER/'p.mp4'
    raw = path.read_bytes()
    hvcc = raw.index(b'hvcC')+4
    _, first, _ = ENTRY.unpack_from(request(binary, 'video', path, b'q'), HEADER.size)
    assert raw[first+4:first+6] == b'\x28\x01'  # one IDR_N_LP
    with tempfile.TemporaryDirectory() as folder:
        bad = Path(folder)/'bad.mp4'
        # Wrong version, profile disagrees with SPS, wrong chroma, mixed depths, reserved length,
        # empty parameter array list and a VPS extending beyond hvcC.
        for i, patch in [(0, b'\0'), (1, b'\x02'), (16, b'\xfe'), (17, b'\xfa'),
                         (21, b'\x0e'), (22, b'\0'), (26, b'\xff\xff')]:
            pos = hvcc+i
            bad.write_bytes(raw[:pos]+patch+raw[pos+len(patch):])
            assert not request(binary, 'probe', bad, success=False), i
        # Empty/truncated NAL, forbidden bit, nonzero layer, zero temporal ID,
        # missing first_slice_segment_in_pic_flag. Do not return partial pixels.
        for i, patch in [(0, bytes(4)), (0, b'\xff'*4), (4, b'\xa8'),
                         (5, b'\x09'), (5, b'\0'), (6, b'\0')]:
            pos = first+i
            bad.write_bytes(raw[:pos]+patch+raw[pos+len(patch):])
            assert not request(binary, 'frames', bad, bytes(4), success=False), i

        # FFmpeg trace_headers for the first IDR: a 64-bit header including
        # the NAL header. Two 12-bit entry_point_offset_minus1 fields at bit
        # offsets 37 and 49 delimit substreams of 2202, 930 and 1042 bytes.
        path = FOLDER/'p-wpp.mp4'
        raw = path.read_bytes()
        _, first, size = ENTRY.unpack_from(request(binary, 'video', path, b'q'), HEADER.size)
        start = first+4
        header = int.from_bytes(raw[start:start+8], 'big')
        assert size == 4186 and header == 0x2801acac644c9d0c
        for changed in (header ^ (1<<34),    # 1 entry for 3 CTU rows
                        header ^ (1<<27),    # offset_len_minus1 = 12, not 11
                        header - (1<<15),    # first substream short by 1
                        header + (1<<15),    # first substream long by 1
                        header | (4095<<3)): # second substream exceeds sample
            bad.write_bytes(raw[:start]+changed.to_bytes(8, 'big')+raw[start+8:])
            assert not request(binary, 'frames', bad, bytes(4), success=False)
        for end, value in ((2210, 0x40), (3140, 0xd0), (4182, 0x70)):
            at = start+end-1
            assert raw[at] == value
            # Clear the stop bit, then independently set a forbidden pad bit.
            for changed in (value & (value-1), value | 1):
                bad.write_bytes(raw[:at]+bytes([changed])+raw[at+1:])
                assert not request(binary, 'frames', bad, bytes(4), success=False), (end, changed)


def check_hevc(binary):
    for name, (width, height, digest) in MATRIX.items():
        path = FOLDER/(name+'.mp4')
        info = request(binary, 'probe', path)
        assert HEADER.unpack(info) == (b'RPV1', width, height, 6, 48000, 0, 12, 12288, 6144), name
        index = request(binary, 'video', path, b'q')
        assert index[:HEADER.size] == info and len(index) == HEADER.size+12*ENTRY.size+16
        for i, (pts, pos, n) in enumerate(ENTRY.iter_unpack(index[HEADER.size:-16])):
            assert pts == i*512 and 0 < n <= path.stat().st_size-pos, (name, i)
        frames(binary, path, width, height, 12, digest)
    demo(binary)
    invalid(binary)
    print(f'HEVC: {12*len(MATRIX)+384} exact I420 frames, {8*(len(MATRIX)+2)} seeks, '
          'MP4/MKV AAC alignment + 8 audio seeks, 24 invalid cases passed')


if __name__ == '__main__':
    import sys
    check_hevc(Path(sys.argv[1]).resolve())
