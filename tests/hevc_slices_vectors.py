"""Offline HEVC independent-slice regression. Run with a player binary argument.

hevc_slices_generate.py derives reference.json from FFmpeg's native 8/10-bit
planar output and ffprobe's display-sorted packet timestamps, offsets and sizes.
"""
from hashlib import sha256
import json
from pathlib import Path
import struct

from avc_vectors import FIXTURES, request
from mkv_vectors import HEADER, ENTRY, STATUS, _control


FOLDER = FIXTURES/'hevc-slices'
DEMO = 'Twilight-Slices10'
AUDIO_SEEKS = (198000, 1, 383039, 1023)


def check_slices(path, rows, expected):
    # The fixtures use 4-byte NAL lengths, with in-band parameter sets on
    # intra-only pictures. Each VCL starts an independent slice in these PPSs.
    data = path.read_bytes()
    for i, (_, pos, size) in enumerate(rows):
        end = pos+size
        assert end <= len(data), (path, i)
        first = []
        while pos < end:
            length, = struct.unpack_from('>I', data, pos)
            pos += 4
            assert 3 <= length <= end-pos, (path, i, pos)
            if (data[pos] >> 1) & 63 < 32:
                first.append(data[pos+2] >> 7)
            pos += length
        assert first == [1]+[0]*(expected-1), (path, i, first)


def check_video(binary, path, ref, count):
    demo = path.stem == DEMO
    scale = 1000000 if path.suffix == '.mkv' else 12288
    info = request(binary, 'probe', path)
    expected = (b'RPV2' if demo else b'RPV1', ref['width'], ref['height'],
                7 if ref['depth'] == 10 else 6, 48000, int(demo), count, scale, scale*count//24)
    assert HEADER.unpack(info) == expected, (path, HEADER.unpack(info))
    if demo:
        header, rows, pcm = _control(binary, path, 384000, AUDIO_SEEKS)
        assert header == info and any(pcm), path
        index = b''.join(ENTRY.pack(*row) for row in rows)
    else:
        reply = request(binary, 'video', path, b'q')
        assert reply[:HEADER.size] == info and len(reply) == HEADER.size+count*ENTRY.size+STATUS.size
        assert STATUS.unpack_from(reply, len(reply)-STATUS.size) == (0, 48000, 48000, 0, 100, 0)
        index = reply[HEADER.size:-STATUS.size]
        rows = ENTRY.iter_unpack(index)
        pcm = None
    assert sha256(index).hexdigest() == ref['index_sha256'], (path, 'PTS, offset or size')
    check_slices(path, rows, ref['slices'])
    return pcm


def check_frames(binary, path, ref, count):
    stride = 8+ref['width']*ref['height']*3//2*(2 if ref['depth'] == 10 else 1)

    def read(order):
        keys = struct.pack(f'<{len(order)}I', *order)
        data = memoryview(request(binary, 'frames', path, keys))
        assert len(data) == len(order)*stride, (path, len(data))
        for i, index in enumerate(order):
            assert struct.unpack_from('<II', data, i*stride) == (index, stride-8), (path, i)
        return data

    middle = count//2
    seeks = (middle, middle-3, middle+1, middle-1, 1, count-1, 0, 2, 2)
    raw = read((*range(count), *seeks))
    digest = sha256()
    for i in range(count):
        digest.update(raw[i*stride+8:(i+1)*stride])
    assert digest.hexdigest() == ref['yuv_sha256'], (path, 'Y/Cb/Cr differ from FFmpeg')

    def compare(data, order):
        for i, index in enumerate(order):
            assert data[i*stride:(i+1)*stride] == raw[index*stride:(index+1)*stride], (path, 'seek', index)

    compare(raw[count*stride:], seeks)
    total = len(seeks)
    if path.stem in ('open', 'open10'):
        # CRA 12 precedes RASL 9/10/11 in decode order. Exercise both start
        # paths without letting a prior sequential read populate the cache.
        for order in ((12, 13, 11, 9, 16), (10, 9, 12, 11, 23)):
            compare(read(order), order)
            total += len(order)
    return total


def check_hevc_slices(binary):
    refs = json.loads((FOLDER/'reference.json').read_bytes())
    assert len(refs) == 13 and {DEMO+'.mp4', DEMO+'.mkv', 'open.mp4', 'open10.mp4'} <= refs.keys()
    frames = seeks = 0
    audio = []
    for name, ref in refs.items():
        path = FOLDER/name
        count = 192 if path.stem == DEMO else 24
        pcm = check_video(binary, path, ref, count)
        if pcm is not None:
            audio.append(pcm)
        seeks += check_frames(binary, path, ref, count)
        frames += count
    assert audio[0] == audio[1], 'MP4/MKV AAC alignment'
    print(f'HEVC slices: {frames} exact 8/10-bit frames and index entries, {seeks} seek requests, '
          f'MP4/MKV AAC alignment + {2*len(AUDIO_SEEKS)} audio seeks passed')


if __name__ == '__main__':
    import sys
    check_hevc_slices(Path(sys.argv[1]).resolve())
