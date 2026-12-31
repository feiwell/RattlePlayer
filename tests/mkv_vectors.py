"""Offline Matroska regressions: fixed remux, synthetic EBML and laced audio.

Twilight.mkv was remuxed from Twilight-Slices.mp4 with FFmpeg 8.1.4:
    ffmpeg -i Twilight-Slices.mp4 -map 0:v -map 0:a -c copy Twilight.mkv
The independent decoder supplied the I420 digest below. No media tools at runtime.
"""
from hashlib import sha256
from pathlib import Path
import struct
import tempfile

from avc_vectors import FIXTURES, request


HEADER = struct.Struct('<4sIIIIIIQQ')
ENTRY = struct.Struct('<QQI')
STATUS = struct.Struct('<IIIHBB')
MKV = FIXTURES/'Twilight.mkv'
MP4 = FIXTURES/'Twilight-Slices.mp4'
ORDER = (0, 1, 2, 3, 4, 48, 191, 24, 121, 1, 97, 0)
GOLDEN = '4c470bafc8dc1762ea0066885a2f449757264e2296ddb3a1bdaa4cbdfaf9cb56'


def _seek(frame):
    return b'j' + struct.pack('<I', frame)


def _control(binary, path, frames, seeks):
    # Seek while paused, read one block and return to pause, then decode in order.
    commands = b' ' + b''.join(_seek(t)+b' . ' for t in seeks) + _seek(0)+b' '+b'.'*(frames//960)
    data = request(binary, 'video', path, commands)
    count = HEADER.unpack_from(data)[6]
    cursor = HEADER.size + ENTRY.size*count
    index = list(ENTRY.iter_unpack(data[HEADER.size:cursor]))

    def packet(position, size=0, paused=0):
        nonlocal cursor
        actual = STATUS.unpack_from(data, cursor)
        assert actual == (position, frames, 48000, size, 100, paused), (path, actual)
        cursor += STATUS.size+size
        return data[cursor-size:cursor]

    packet(0)
    packet(0, paused=1)
    parts = []
    for t in seeks:
        packet(t, paused=1)
        packet(t)
        parts.append(packet(t+960, 3840))
        packet(t+960, paused=1)
    packet(0, paused=1)
    packet(0)
    pcm = b''.join(packet(end, 3840) for end in range(960, frames+1, 960))
    assert len(pcm) == frames*4 and cursor == len(data)
    for t, part in zip(seeks, parts):
        assert part == pcm[4*t:4*(t+960)], (path, 'audio seek', t)
    return data[:HEADER.size], index, pcm


def _remux(binary):
    header = request(binary, 'probe', MKV)
    assert HEADER.unpack(header) == (b'RPV2', 480, 270, 5, 48000, 1, 192, 1000000, 8000000)
    info, index, pcm = _control(binary, MKV, 384000, (192000, 1, 383039, 1023, 96001))
    assert info == header
    # MP4 discards its first 1024 AAC samples using elst. The MKV begins at
    # audio t=0, video t=21 ms (one 48 kHz AAC packet at millisecond precision).
    _, original, expected = _control(binary, MP4, 384000, ())
    assert any(pcm) and pcm == expected, 'AAC timestamp alignment differs from source MP4'
    mkv, mp4 = MKV.read_bytes(), MP4.read_bytes()
    assert len(index) == len(original) == 192
    for i, ((pts, off, size), (_, start, length)) in enumerate(zip(index, original)):
        assert pts == round(i*1000/24)*1000, ('display PTS', i, pts)
        assert size == length and mkv[off:off+size] == mp4[start:start+length], ('AVC packet', i)
    keys = struct.pack(f'<{len(ORDER)}I', *ORDER)
    reply = request(binary, 'frames', MKV, keys)
    assert reply == request(binary, 'frames', MP4, keys), 'AVC IDR / B-frame seeking differs'
    size = 480*270*3//2
    assert len(reply) == len(ORDER)*(8+size)
    digest = sha256()
    for i, index in enumerate(ORDER):
        offset = i*(8+size)
        assert struct.unpack_from('<II', reply, offset) == (index, size)
        digest.update(reply[offset+8:offset+8+size])
    assert digest.hexdigest() == GOLDEN, 'MKV I420 differs from independent decode'
    return reply[:8+size], pcm[:4800*4]


def _uint(n):
    return n.to_bytes(max(1, (n.bit_length()+7)//8), 'big')


def _vint(n):
    width = max(1, ((n+1).bit_length()+6)//7)
    return (n | (1 << (7*width))).to_bytes(width, 'big')


def _element(tag, payload):
    if isinstance(payload, int):
        payload = _uint(payload)
    return _uint(tag) + _vint(len(payload)) + payload


def _block(track, time, body, flags=0x80, tag=0xa3):
    return _element(tag, _vint(track) + struct.pack('>hB', time, flags) + body)


def _synthetic(binary, folder, first, reference_pcm):
    # One real IDR access unit and the matching CodecPrivate from the MP4.
    source = MP4.read_bytes()
    avcc_pos = source.index(b'avcC')
    size = struct.unpack_from('>I', source, avcc_pos-4)[0]-8
    avcc = source[avcc_pos+4:avcc_pos+4+size]
    first_offset = source.index(b'mdat')+4
    idr = source[first_offset:first_offset+7600]
    assert len(avcc) == 46 and avcc in MKV.read_bytes()
    e = _element
    header = e(0x1a45dfa3, e(0x4286, 1)+e(0x42f7, 1)+e(0x42f2, 4)+e(0x42f3, 8)
               +e(0x4282, b'matroska')+e(0x4287, 4)+e(0x4285, 2))
    def video_track(codec=b'V_MPEG4/ISO/AVC', extra=b''):
        return e(0xae, e(0xd7, 1)+e(0x73c5, 1)+e(0x83, 1)+e(0x86, codec)
                 +e(0x63a2, avcc)+e(0x23e383, 100000000)+e(0xe0, e(0xb0, 480)+e(0xba, 270))+extra)

    video = video_track()
    audio = e(0xae, e(0xd7, 2)+e(0x73c5, 2)+e(0x83, 2)+e(0x86, b'A_PCM/INT/LIT')
              +e(0xe1, e(0xb5, struct.pack('>f', 48000))+e(0x9f, 2)+e(0x6264, 16)))
    simple = _block(1, 0, idr)
    group = e(0xa0, _block(1, 0, idr, 0, 0xa1)+e(0x9b, 100))

    def movie(sound=b'', *, picture=simple, origin=0, unknown=False, scale=1000000,
              extra_tracks=b'', track=video, sound_track=audio, duration=100):
        info = e(0x1549a966, e(0x2ad7b1, scale)+e(0x4489, struct.pack('>d', duration+origin))
                 +e(0x4d80, b'test')+e(0x5741, b'test'))
        tracks = e(0x1654ae6b, track + (sound_track if sound else b'') + extra_tracks)
        cluster = e(0x1f43b675, e(0xe7, origin) + picture + sound)
        body = info + tracks + cluster
        return header + (_uint(0x18538067)+b'\xff'+body if unknown else e(0x18538067, body))

    samples = b''.join(struct.pack('<hh', i, -i) for i in range(1, 2401))
    # Three subframes of 3840, 3200 and 2560 bytes: EBML delta = -640.
    def xiph(n):
        return b'\xff'*(n//255) + bytes([n%255])

    laces = [(0x82, b'\x02'+xiph(3840)+xiph(3200)), (0x84, b'\x02'),
             (0x86, b'\x02'+_vint(3840)+_vint(8191-640))]
    subtitles = e(0xae, e(0xd7, 3)+e(0x73c5, 3)+e(0x83, 17)+e(0x86, b'S_TEXT/UTF8'))
    sub_block = e(0xa0, _block(3, 0, b'Test', 0, 0xa1)+e(0x9b, 50))
    good = [('silent', movie(), b''), ('block-group', movie(picture=group, unknown=True), b''),
            ('ignore-sub-track', movie(picture=simple+sub_block, extra_tracks=subtitles), b''),
            ('early', movie(_block(2, -10, samples), origin=10), samples[480*4:]),
            ('late', movie(_block(2, 10, samples)), bytes(480*4)+samples)]
    for flags, table in laces:
        good.append((f'lace-{flags}', movie(_block(2, 0, table+samples, flags)), samples))
    for label, raw, expected in good:
        path = folder/(label+'.mkv')
        path.write_bytes(raw)
        info, index, pcm = _control(binary, path, 4800, (1919, 0, 479, 960))
        assert HEADER.unpack(info) == (b'RPV1', 480, 270, 5, 48000, 2 if expected else 0, 1, 1000000, 100000), label
        assert index == [(0, raw.index(idr), len(idr))], label
        assert pcm == expected.ljust(4800*4, b'\0'), label
        assert request(binary, 'frames', path, bytes(4)) == first, label

    # Alter the existing AAC CodecPrivate in-place, preserving the EBML sizes.
    asc = bytes.fromhex('63a285118856e500')
    assert MKV.read_bytes().count(asc) == 1
    # Some muxers timestamp both tracks at zero and store preroll in ns.
    # Keep the real AAC bytes but replace the container and packet times.
    source = MKV.read_bytes()
    packets = [(10097, 520), (11583, 298), (11888, 329), (12756, 323), (13086, 314), (14016, 340)]
    aac = e(0xae, e(0xd7, 2)+e(0x73c5, 2)+e(0x83, 2)+e(0x86, b'A_AAC')+asc
            +e(0x56aa, 21333333)+e(0xe1, e(0xb5, struct.pack('>d', 48000))+e(0x9f, 1)))
    stream = b''.join(_block(2, round(i*1024/48), source[off+4:off+4+n])
                      for i, (off, n) in enumerate(packets))
    path = folder/'codec-delay.mkv'
    path.write_bytes(movie(stream, sound_track=aac, duration=121))
    info, _, pcm = _control(binary, path, 4800, (1, 1024, 0))
    assert HEADER.unpack(info) == (b'RPV2', 480, 270, 5, 48000, 1, 1, 1000000, 100000)
    assert pcm == reference_pcm
    bad = {
        'truncated': movie()[:-1],
        'zero-size-marker': header+_uint(0x18538067)+b'\0',
        'zero-timebase': movie(scale=0),
        'hevc-with-avc-private': movie(track=video_track(b'V_MPEGH/ISO/HEVC')),
        'he-aac': MKV.read_bytes().replace(asc, bytes.fromhex('63a285298856e500')),
        'duplicate-track': movie(extra_tracks=video),
        'bad-timecode': movie(picture=_block(1, -1, idr)),
        'before-origin': movie(picture=_block(1, 40, idr)+simple),
        'content-encoding': movie(track=video_track(extra=e(0x6d80, e(0x6240, b'')))),
        'invisible-frame': movie(picture=_block(1, 0, idr, 0x88)),
        'bad-duration': movie().replace(struct.pack('>d', 100), struct.pack('>d', float('nan'))),
        'unsupported-depth': movie(_block(2, 0, samples)).replace(e(0x6264, 16), e(0x6264, 24)),
        'no-sync': movie(picture=_block(1, 0, idr, 0)),
        'duplicate-pts': movie(picture=simple+simple),
        'partial-pcm': movie(_block(2, 0, samples[:-1])),
        'audio-gap': movie(_block(2, 0, samples[:1920])+_block(2, 30, samples[1920:])),
        'truncated-xiph': movie(_block(2, 0, b'\x01\xff\xff', 0x82)),
        'indivisible-fixed': movie(_block(2, 0, b'\x02'+samples[:-4], 0x84)),
        'negative-ebml-size': movie(_block(2, 0, b'\x02\x84\x80'+samples, 0x86)),
        'bad-track-vint': movie(picture=e(0xa3, b'\0\0\0\x80'+idr)),
    }
    for label, raw in bad.items():
        path = folder/(label+'.mkv')
        path.write_bytes(raw)
        assert not request(binary, 'probe', path, success=False), label
    return len(good)+1, len(bad)


def check_mkv(binary):
    first, pcm = _remux(binary)
    with tempfile.TemporaryDirectory() as directory:
        valid, invalid = _synthetic(binary, Path(directory), first, pcm)
    print(f'MKV: 192 AVC packets, {len(ORDER)} I420 requests, 384000 AAC pairs + 5 seeks; '
          f'{valid} synthetic timelines, {invalid} invalid cases passed')


if __name__ == '__main__':
    import sys
    check_mkv(Path(sys.argv[1]).resolve())
