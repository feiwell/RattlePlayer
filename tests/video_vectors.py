"""Small deterministic video containers and a byte-for-byte --video oracle.

No codec or imaging dependencies: callers can supply their own frame bytes.
PCM, when present, is interleaved signed little-endian 16-bit data.
"""
from fractions import Fraction
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import zlib


def _chunk(tag, body):
    return tag + struct.pack('<I', len(body)) + body + bytes(len(body) & 1)


def _list(kind, body):
    return _chunk(b'LIST', kind + body)


def _fourcc(value):
    code = value.encode('ascii') if isinstance(value, str) else value
    if len(code) != 4:
        raise ValueError('expected a four-byte codec tag')
    return code


def avi(frames, width, height, fps=10, pcm=None, rate=48000, channels=1, codec='MJPG', nested=False):
    """AVI 1.0. For 'DIB ' pass DWORD-padded BGR rows, negative height for top-down."""
    frames = list(frames)
    codec = _fourcc(codec)
    raw = codec == b'DIB '
    fps = Fraction(str(fps)).limit_denominator(1_000_000)
    stride = channels * 2
    peak = max(map(len, frames), default=0)
    avih = struct.pack('<14I', round(1_000_000 / fps), 0, 0, 0x10, len(frames), 0,
                       1 + int(pcm is not None), peak, width, abs(height), 0, 0, 0, 0)

    def stream(kind, handler, scale, frequency, length, buffer, unit, fmt, w=0, h=0):
        header = struct.pack('<4s4sIHH8I4h', kind, handler, 0, 0, 0, 0, scale, frequency,
                             0, length, buffer, 0xffffffff, unit, 0, 0, w, h)
        return _list(b'strl', _chunk(b'strh', header) + _chunk(b'strf', fmt))

    bitmap = struct.pack('<IiiHH4sIiiII', 40, width, height, 1, 24,
                         bytes(4) if raw else codec, peak, 0, 0, 0, 0)
    streams = stream(b'vids', codec, fps.denominator, fps.numerator, len(frames),
                     peak, 0, bitmap, width, abs(height))
    if pcm is not None:
        fmt = struct.pack('<HHIIHH', 1, channels, rate, rate*stride, stride, 16)
        streams += stream(b'auds', bytes(4), stride, rate*stride, len(pcm)//stride,
                          max(stride, len(pcm)), stride, fmt)
    hdrl = _list(b'hdrl', _chunk(b'avih', avih) + streams)
    movi, idx = bytearray(), bytearray()
    cursor = 0
    for i, image in enumerate(frames):
        chunks = [(b'00db' if raw else b'00dc', image)]
        if pcm is not None:
            end = len(pcm) if i+1 == len(frames) else min(len(pcm), ((i+1)*rate//fps)*stride)
            if end > cursor:
                chunks.append((b'01wb', pcm[cursor:end]))
            cursor = end
        record = bytearray()
        for tag, data in chunks:
            # idx1 offsets point to each chunk header, relative to the 'movi' tag.
            offset = 4 + len(movi) + (12 if nested else 0) + len(record)
            idx.extend(struct.pack('<4sIII', tag, 0x10, offset, len(data)))
            record.extend(_chunk(tag, data))
        movi.extend(_list(b'rec ', record) if nested else record)
    return _chunk(b'RIFF', b'AVI ' + hdrl + _list(b'movi', movi) + _chunk(b'idx1', idx))


def _box(kind, data):
    return struct.pack('>I4s', 8 + len(data), kind) + data


def _full(kind, data=b'', flags=0):
    return _box(kind, struct.pack('>I', flags) + data)


def _words(*values):
    return struct.pack(f'>{len(values)}I', *values)


def mov(frames, width, height, fps=10, pcm=None, rate=48000, channels=1, codec='jpeg', co64=False,
        *, deltas=None):
    """QuickTime/ISO BMFF. Optional variable durations are expressed in milliseconds."""
    frames = list(frames)
    fps = Fraction(str(fps)).limit_denominator(1_000_000)
    stride = 2 * channels
    ftyp = _box(b'ftyp', (b'isom' if co64 else b'qt  ') + _words(0) + b'qt  isom')
    mdat = bytearray()
    video, audio = [], []

    def append_chunk(table, data, count):
        table.append((len(ftyp) + 8 + len(mdat), count))
        mdat.extend(data)

    # Multiple samples per chunk and a final short chunk exercise stsc changes.
    for i in range(0, len(frames), 2):
        pair = frames[i:i+2]
        append_chunk(video, b''.join(pair), len(pair))
    if pcm is not None:
        if len(pcm) % stride:
            raise ValueError('partial PCM frame')
        for i in range(0, len(pcm), 997*stride):
            data = pcm[i:i+997*stride]
            append_chunk(audio, data, len(data)//stride)

    def sample_table(entry, chunks, delta, unit):
        count = sum(n for _, n in chunks)
        stsd = _full(b'stsd', _words(1) + entry)
        if not unit and deltas is not None:
            stts = _full(b'stts', _words(len(deltas)) + b''.join(_words(1, d) for d in deltas))
        else:
            stts = _full(b'stts', _words(1, count, delta))
        runs = [_words(i+1, n, 1) for i, (_, n) in enumerate(chunks) if not i or n != chunks[i-1][1]]
        stsc = _full(b'stsc', _words(len(runs)) + b''.join(runs))
        sizes = b'' if unit else b''.join(_words(len(image)) for image in frames)
        stsz = _full(b'stsz', _words(unit, count) + sizes)
        offsets = b''.join(struct.pack('>Q' if co64 else '>I', start) for start, _ in chunks)
        stco = _full(b'co64' if co64 else b'stco', _words(len(chunks)) + offsets)
        return _box(b'stbl', stsd + stts + stsc + stsz + stco)

    matrix = _words(65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30)
    scale = fps.numerator
    duration = len(frames) * fps.denominator
    if deltas is not None:
        if len(deltas) != len(frames) or min(deltas) <= 0:
            raise ValueError('one positive duration per video sample required')
        scale, duration = 1000, sum(deltas)
    dinf = _box(b'dinf', _full(b'dref', _words(1) + _full(b'url ', flags=1)))

    def track(kind, ticks, length, header, stbl):
        visual = kind == b'vide'
        volume = 0 if visual else 256
        dims = _words(width << 16, height << 16) if visual else bytes(8)
        movie_time = round(length * scale / ticks)
        tkhd = _full(b'tkhd', _words(0, 0, 1 if visual else 2, 0, movie_time) + bytes(12)
                     + struct.pack('>HH', volume, 0) + matrix + dims, 7)
        mdhd = _full(b'mdhd', _words(0, 0, ticks, length, 0x55c40000))
        hdlr = _full(b'hdlr', bytes(4) + kind + bytes(12) + b'\0')
        minf = _box(b'minf', header + dinf + stbl)
        return _box(b'trak', tkhd + _box(b'mdia', mdhd + hdlr + minf))

    mvhd = _full(b'mvhd', _words(0, 0, scale, duration, 65536, 1 << 24) + bytes(8)
                 + matrix + bytes(24) + _words(3))
    common = bytes(6) + b'\0\1'
    visual = _box(_fourcc(codec), common + bytes(16) + struct.pack('>HHIIIH', width, height,
                  72 << 16, 72 << 16, 0, 1) + bytes(32) + struct.pack('>HH', 24, 0xffff))
    tracks = track(b'vide', scale, duration, _full(b'vmhd', bytes(8), 1),
                   sample_table(visual, video, fps.denominator, 0))
    if pcm is not None:
        sound = _box(b'sowt', common + bytes(8) + struct.pack('>HHHHI', channels, 16, 0, 0, rate << 16))
        tracks += track(b'soun', rate, len(pcm)//stride, _full(b'smhd', bytes(4)),
                        sample_table(sound, audio, 1, stride))
    return ftyp + _box(b'mdat', mdat) + _box(b'moov', mvhd + tracks)


def _png(index, width=8, height=8):
    def part(kind, payload):
        return _words(len(payload)) + kind + payload + _words(zlib.crc32(kind + payload))
    color = bytes((29*index, 120, 200-index))
    pixels = (b'\0' + color*width)*height
    return (b'\x89PNG\r\n\x1a\n' + part(b'IHDR', _words(width, height) + bytes((8, 2, 0, 0, 0)))
            + part(b'IDAT', zlib.compress(pixels)) + part(b'IEND', b''))


def _jpeg(index):
    # A single 8x8 neutral MCU. Both Huffman tables have one one-bit code:
    # DC difference zero and end-of-block. Three pairs + two pad bits = 0x03.
    def segment(marker, data):
        return bytes((255, marker)) + struct.pack('>H', len(data)+2) + data
    huffman = b'\1' + bytes(16)
    return (b'\xff\xd8' + segment(0xfe, b'x'*(index+1))
            + segment(0xdb, b'\0' + b'\1'*64)
            + segment(0xc0, bytes((8, 0, 8, 0, 8, 3, 1, 17, 0, 2, 17, 0, 3, 17, 0)))
            + segment(0xc4, b'\0' + huffman + b'\x10' + huffman)
            + segment(0xda, bytes((3, 1, 0, 2, 0, 3, 0, 0, 63, 0))) + b'\x03\xff\xd9')


def _cases():
    # A seven-pixel DIB row needs three padding bytes. Payloads are deliberately
    # distinguishable so an index offset, order or padding error cannot pass.
    dib = [(bytes((50, 60, 17*i))*7 + b'pad')*8 for i in range(3)]
    jpeg = [_jpeg(i) for i in range(3)]
    png = [_png(i) for i in range(3)]
    mono = b''.join(struct.pack('<h', i-5000) for i in range(10204))
    stereo = b''.join(struct.pack('<hh', i, -i) for i in range(16000))
    resample = struct.pack('<hh', -789, 317)*13230
    yield 'AVI DIB short mono', avi, dib, 7, 8, 'DIB ', 3, mono, 48000, 1, {}
    yield 'AVI top-down', avi, dib, 7, -8, 'DIB ', 4, None, 48000, 0, {}
    yield 'AVI nested MJPG', avi, jpeg, 8, 8, 'MJPG', 1, stereo, 48000, 2, {'nested': True}
    yield 'AVI 44.1 kHz', avi, jpeg, 8, 8, 'MJPG', 1, resample, 44100, 2, {}
    yield 'MOV PNG silent', mov, png, 8, 8, 'png ', 2, None, 48000, 0, {}
    yield 'MOV JPEG short mono', mov, jpeg, 8, 8, 'jpeg', 1, mono, 48000, 1, {}
    yield 'MP4 PNG co64', mov, png, 8, 8, 'png ', 2, stereo, 48000, 2, {'co64': True}
    yield 'MOV variable frame timing', mov, png, 8, 8, 'png ', 2, None, 48000, 0, {'deltas': (35, 152, 113)}
    yield 'MOV 44.1 kHz', mov, png, 8, 8, 'png ', 2, resample, 44100, 2, {}


def _invalid():
    images = [_jpeg(i) for i in range(3)]
    riff = avi(images, 8, 8)
    qt = mov(images, 8, 8)
    yield 'AVI truncated', riff[:riff.index(b'00dc')+20]
    yield 'AVI unsupported video', avi(images, 8, 8, codec='XVID')
    yield 'AVI zero fps', _replace(riff, riff.index(b'strh')+8+24, bytes(4))
    yield 'AVI oversized chunk', _replace(riff, riff.index(b'00dc')+4, b'\xff'*4)
    yield 'AVI undersized raw image', avi([bytes(8)], 8, 8, codec='DIB ')
    yield 'AVI invalid PCM alignment', avi(images, 8, 8, pcm=bytes(123))
    yield 'MOV truncated', qt[:-9]
    yield 'MOV unsupported video', mov(images, 8, 8, codec='avc1')
    yield 'MOV sample outside mdat', _replace(qt, qt.index(b'stco')+12, _words(4))
    large = mov(images, 8, 8, co64=True)
    yield 'MOV overflowing offset', _replace(large, large.index(b'co64')+12, b'\xff'*8)
    yield 'MOV zero time scale', _replace(qt, qt.index(b'mdhd')+16, bytes(4))
    yield 'MOV sample size overflow', _replace(qt, qt.index(b'stsz')+16, b'\xff'*4)
    yield 'MOV invalid first chunk', _replace(qt, qt.index(b'stsc')+12, _words(0))
    yield 'MOV time sample mismatch', _replace(qt, qt.index(b'stts')+12, _words(1))
    yield 'MOV invalid track format', mov(images, 8, 8, pcm=bytes(400)).replace(b'sowt', b'mp4a')


def _replace(data, pos, value):
    return data[:pos] + value + data[pos+len(value):]


_HEADER = struct.Struct('<4sIIIIIIQQ')
_INDEX = struct.Struct('<QQI')


def _commands(rate, channels, pcm):
    # 3 frames at 10 fps. Render the entire track after two short random reads.
    # Seek targets at 44.1 kHz fall on exact resampling phase boundaries.
    frames = 3*rate//10
    if channels == 0:
        expected = bytes(14400*4)
    elif rate == 44100:
        # The oracle is a DC stereo pair, preserved exactly at every phase.
        expected = pcm[:4]*14400
    else:
        data = pcm[:frames*channels*2].ljust(frames*channels*2, b'\0')
        expected = data if channels == 2 else b''.join(data[i:i+2]*2 for i in range(0, len(data), 2))
    block = rate//50
    def status(pos, size=0, paused=0):
        offset = pos*48000//rate*4
        return struct.pack('<IIIHBB', pos, frames, rate, size, 100, paused) + expected[offset-size:offset]
    keys = bytearray(b' .')
    packets = bytearray(status(0) + status(0, paused=1)*2)
    first, second = (4788, 992) if rate == 48000 else (4410, 882)
    keys.extend(b'j' + struct.pack('<I', first) + b' .')
    packets.extend(status(first, paused=1) + status(first) + status(first+block, 3840))
    keys.extend(b'j' + struct.pack('<I', second) + b'.')
    packets.extend(status(second) + status(second+block, 3840))
    keys.extend(b'j' + bytes(4) + b'.'*15)
    packets.extend(status(0))
    for i in range(1, 16):
        packets.extend(status(i*block, 3840))
    return keys, packets


def check_video(binary):
    """Verify the RPV1 table, source slices, pause, seek, PCM and EOF."""
    with tempfile.TemporaryDirectory() as folder:
        def invoke(data, suffix, keys):
            path = Path(folder) / ('视频 & test.' + suffix)
            path.write_bytes(data)
            return subprocess.run([str(binary), '--video', str(path)], input=keys,
                                  capture_output=True, timeout=10)
        for valid, case in enumerate(_cases(), 1):
            name, pack, images, w, h, codec, tag, pcm, rate, channels, options = case
            data = pack(images, w, h, codec=codec, pcm=pcm, rate=rate, channels=channels or 1, **options)
            keys, packets = _commands(rate, channels, pcm)
            result = invoke(data, name.split()[0].lower(), keys)
            output = result.stdout
            if result.returncode or len(output) < _HEADER.size:
                raise SystemExit(f'FAIL {name}: exit {result.returncode}, stderr={result.stderr!r}')
            fields = _HEADER.unpack_from(output)
            scale, duration = fields[-2:]
            if (fields[:-2] != (b'RPV1', w, abs(h), tag, rate, channels, len(images))
                    or not scale or duration*10 != len(images)*scale):
                raise SystemExit(f'FAIL {name}: header {fields!r}')
            pos = _HEADER.size
            time_ms = 0
            deltas = options.get('deltas', [100]*len(images))
            for i, image in enumerate(images):
                pts, offset, size = _INDEX.unpack_from(output, pos)
                if pts*1000 != time_ms*scale or size != len(image) or data[offset:offset+size] != image:
                    raise SystemExit(f'FAIL {name}: frame {i} index {pts}, {offset}, {size}')
                pos += _INDEX.size
                time_ms += deltas[i]
            if output[pos:] != packets:
                at = next((i for i, (a,b) in enumerate(zip(output[pos:], packets)) if a != b),
                          min(len(output)-pos, len(packets)))
                raise SystemExit(f'FAIL {name}: packet byte {at}, got {len(output)-pos} expected {len(packets)}')
        for bad, (name, data) in enumerate(_invalid(), 1):
            result = invoke(data, name.split()[0].lower(), b'q')
            if result.returncode != 1:
                raise SystemExit(f'FAIL {name}: expected rejection, exit {result.returncode}')
    print(f'{valid} video playback and {bad} invalid video cases passed: {Path(binary).name}')


if __name__ == '__main__':
    check_video(Path(sys.argv[1]).resolve())
