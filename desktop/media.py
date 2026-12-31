"""Audio tags and Rattle-probed video metadata for the desktop playlist."""
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import mmap
import os
import struct

from PIL import Image, ImageOps
from . import video


SUFFIXES = ('.wav', '.wave', '.flac', '.mp3') + video.SUFFIXES
_RATES = {8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 88200, 96000}
_ART_BYTES = 12 * 1024 * 1024
_ART_PIXELS = 16 * 1024 * 1024
_FLAC_METADATA = 64 * 1024 * 1024
_MP3_LIMIT = 128 * 1024 * 1024
_MP3_RATES = (44100, 48000, 32000)
_MP3_KBPS = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_TEXT = {b'INAM': 'title', b'IART': 'artist', b'IPRD': 'album', b'IALB': 'album',
         b'TIT2': 'title', b'TPE1': 'artist', b'TALB': 'album'}


@dataclass(frozen=True)
class Track:
    path: Path
    title: str
    artist: str
    album: str
    rate: int
    channels: int
    bits: int
    seconds: float
    floating: bool
    # Offset and size only: an entire playlist should not retain artwork bytes.
    _picture: tuple[int, int] | None = None
    stamp: tuple[int, int] = (0, 0)
    container: str = 'WAV'
    # Compressed MP3 has a bit rate, not a PCM bit depth.
    kbps: int = 0
    video: bool = False
    width: int = 0
    height: int = 0
    fps: float = 0


def _chunks(stream, pos, end, limit):
    for _ in range(limit):
        if pos == end:
            return
        if end - pos < 8:
            break
        stream.seek(pos)
        tag, size = struct.unpack('<4sI', stream.read(8))
        pos += 8
        if size > end - pos:
            break
        yield tag, pos, size
        pos += size
        if size % 2 and not (tag == b'data' and pos == end):
            pos += 1
    raise ValueError('WAV 数据块过多或长度错误')


def _text(raw, codecs):
    for codec in codecs:
        try:
            decoded = raw.decode(codec).partition('\0')[0]
            return ''.join(c if c.isprintable() else ' ' for c in decoded).strip()[:256]
        except UnicodeError:
            continue
    return ''


def _info(stream, offset, size, tags):
    if size < 4 or stream.read(4) != b'INFO':
        return
    for key, _, length in _chunks(stream, offset + 4, offset + size, 128):
        field = _TEXT.get(key)
        if field and field not in tags and 0 < length <= 4096:
            value = _text(stream.read(length), ('utf-8-sig', 'gb18030', 'cp1252'))
            if value:
                tags[field] = value


def _syncsafe(raw):
    if any(x >= 128 for x in raw):
        raise ValueError('ID3 长度错误')
    return raw[0] << 21 | raw[1] << 14 | raw[2] << 7 | raw[3]


def _picture(raw, legacy=False):
    # v2.2 PIC has a three-byte format instead of APIC's zero-terminated MIME.
    if legacy and raw[1:4] not in (b'JPG', b'PNG'):
        return None
    mime_end = 3 if legacy else raw.find(b'\0', 1)
    if mime_end < 2 or mime_end + 2 >= len(raw) or raw[1:mime_end] == b'-->':
        return None
    step = 2 if raw[0] in (1, 2) else 1
    for i in range(mime_end + 2, len(raw) - step + 1, step):
        if raw[i:i + step] == bytes(step):
            return raw[mime_end + 1], i + step
    return None


def _id3(stream, offset, size, tags):
    # Common ID3v2.2–2.4 tags, without compression or unsynchronisation.
    header = stream.read(min(size, 10))
    if len(header) != 10 or header[:3] != b'ID3' or header[3] not in (2, 3, 4) or header[5] & 0xc0:
        return None
    legacy = header[3] == 2
    frame_header = 6 if legacy else 10
    v4 = header[3] == 4
    pos = offset + 10
    end = min(offset + size, pos + _syncsafe(header[6:10]))
    picture = None
    for _ in range(256):
        if pos + frame_header > end:
            break
        stream.seek(pos)
        if legacy:
            key, length = struct.unpack('>3s3s', stream.read(6))
            key = {b'TT2': b'TIT2', b'TP1': b'TPE1', b'TAL': b'TALB', b'PIC': b'APIC'}.get(key)
            flags = 0
        else:
            key, length, _, flags = struct.unpack('>4s4sBB', stream.read(10))
        n = _syncsafe(length) if v4 else int.from_bytes(length, 'big')
        pos += frame_header
        if not n or n > end - pos:
            break
        if key == b'APIC' and not flags and n <= _ART_BYTES:
            result = _picture(stream.read(min(n, 4096)), legacy)
            if result and (picture is None or result[0] == 3):
                kind, skip = result
                picture = (kind, pos + skip, n - skip)
        elif key in _TEXT and not flags and n <= 4096:
            raw = stream.read(n)
            if raw and raw[0] < 4:
                codec = ('latin1', 'utf-16', 'utf-16-be', 'utf-8')[raw[0]]
                value = _text(raw[1:], (codec,))
                if value:
                    tags.setdefault(_TEXT[key], value)
        pos += n
    return picture[1:] if picture else None


def _xing_trim(data):
    # Called only for the metadata frame. The optional encoder block follows
    # frames, bytes, TOC and quality (only those flagged are actually present).
    flags = int.from_bytes(data[4:8], 'big')
    start = 8 + sum(size for flag, size in ((1, 4), (2, 4), (4, 100), (8, 4)) if flags & flag)
    if start + 24 > len(data) or data[start:start+4] not in (b'LAME', b'Lavc', b'Lavf'):
        return 0
    packed = int.from_bytes(data[start+21:start+24], 'big')
    delay, padding = packed >> 12, packed & 4095
    # Decoder latency is added at the start and subtracted at the end.
    return delay + padding if padding >= 529 else 0


def _crc16_mp3(data):
    crc = 0xffff
    for octet in data:
        crc ^= octet << 8
        for _ in range(8):
            crc = ((crc << 1) ^ (0x8005 if crc & 0x8000 else 0)) & 0xffff
    return crc


def _mp3_track(path, stream, info, header):
    end = info.st_size
    if end > _MP3_LIMIT:
        raise ValueError('MP3 文件超过 128 MiB')
    pos, tags, picture = 0, {}, None
    if header[:3] == b'ID3':
        if len(header) < 10 or header[3] not in (2, 3, 4):
            raise ValueError('MP3 的 ID3 标签头无效')
        pos = 10 + _syncsafe(header[6:10])
        if header[3] == 4 and header[5] & 0x10:
            pos += 10
        if pos >= end:
            raise ValueError('ID3 标签过长或缺少 MP3 音频')
        stream.seek(0)
        try:
            picture = _id3(stream, 0, pos, tags)
        except (ValueError, struct.error):
            pass  # Bad optional fields should not hide otherwise playable audio.

    # Every frame has 1152 source samples regardless of bit rate or padding.
    # Walk headers in the metadata worker without copying the compressed track.
    first = pos
    frames = bitrate = trim = 0
    with mmap.mmap(stream.fileno(), end, access=mmap.ACCESS_READ) as data:
        if end >= 128 and data[end-128:end-125] == b'TAG':
            end -= 128
            for idx, key in enumerate(('title', 'artist', 'album')):
                start = end + 3 + idx * 30
                text = _text(data[start:start+30], ('utf-8', 'gb18030', 'latin1'))
                if text:
                    tags.setdefault(key, text)
        while pos < end:
            if pos + 4 > end or data[pos:pos+2] not in (b'\xff\xfa', b'\xff\xfb'):
                raise ValueError('仅支持连续的 MPEG-1 Layer III 帧')
            protected = data[pos+1] == 250
            fmt, mode = data[pos+2], data[pos+3]
            kbps, index = _MP3_KBPS[fmt >> 4], (fmt >> 2) & 3
            # Mode extension bit 0 denotes intensity coding only in joint stereo.
            if not kbps or index == 3 or (mode & 0xd0) == 0x50:
                raise ValueError('MP3 码率、采样率或立体声模式不受支持')
            rate, channels = _MP3_RATES[index], 1 if mode >> 6 == 3 else 2
            if pos == first:
                expected = rate, channels
            elif expected != (rate, channels):
                raise ValueError('MP3 帧间采样率或声道数不一致')
            nxt = pos + 144000 * kbps // rate + ((fmt >> 1) & 1)
            if nxt > end:
                raise ValueError('MP3 音频帧不完整')
            main = pos + (21 if channels == 1 else 36)
            if protected and pos == first:
                # Fail early on a bad first frame. Rattle checks every protected frame.
                if _crc16_mp3(data[pos+2:pos+4] + data[pos+6:main+2]) != int.from_bytes(data[pos+4:pos+6], 'big'):
                    raise ValueError('MP3 首帧 CRC 校验失败')
                if data[main:main+4] not in (b'Xing', b'Info'):
                    main += 2
            if pos == first and data[main:main+4] in (b'Xing', b'Info'):
                trim = _xing_trim(data[main:nxt])
            else:
                frames += 1
                bitrate += kbps
            pos = nxt
    if not frames:
        raise ValueError('缺少 MP3 音频帧')
    samples = frames * 1152
    if trim < samples:
        samples -= trim
    return Track(path, tags.get('title', path.stem), tags.get('artist', ''), tags.get('album', ''),
                 rate, channels, 0, samples / rate, False, picture, (info.st_size, info.st_mtime_ns),
                 'MP3', round(bitrate / frames))


def _format(raw, size):
    if len(raw) < 16:
        raise ValueError('WAV 格式块过短')
    code, channels, rate, byte_rate, stride, bits = struct.unpack_from('<HHIIHH', raw)
    if code == 0xfffe:
        if len(raw) < 40 or raw[28:40] != bytes.fromhex('00001000800000aa00389b71'):
            raise ValueError('不支持的 WAV 扩展格式')
        extra, valid, mask, code = struct.unpack_from('<HHII', raw, 16)
        if not 22 <= extra <= size - 18 or valid != bits or mask not in (0, 4 if channels == 1 else 3):
            raise ValueError('不支持的 WAV 扩展参数')
    if not (code == 1 and bits in (8, 16, 24, 32) or code == 3 and bits == 32):
        raise ValueError('不支持的 WAV 编码')
    if rate not in _RATES or channels not in (1, 2) or stride != channels * (bits // 8) or byte_rate != rate * stride:
        raise ValueError('不支持的 WAV 采样率、声道或帧大小')
    return rate, channels, bits, stride, code == 3


def _vorbis_comments(raw, tags):
    # Unlike the enclosing metadata blocks, comment lengths are little-endian.
    if len(raw) < 8:
        return
    pos = 4 + int.from_bytes(raw[:4], 'little')
    count = int.from_bytes(raw[pos:pos+4], 'little')
    pos += 4
    for _ in range(min(count, 512)):
        if pos + 4 > len(raw):
            break
        n = int.from_bytes(raw[pos:pos+4], 'little')
        pos += 4
        if pos + n > len(raw):
            break
        if n <= 4096:
            key, _, value = raw[pos:pos+n].partition(b'=')
            field = key.lower()
            if field in (b'title', b'artist', b'album'):
                text = _text(value, ('utf-8',))
                if text:
                    tags.setdefault(field.decode('ascii'), text)
        pos += n


def _flac_picture(stream, end):
    # Read only the descriptor here, not the picture itself. Never dereference URLs.
    if end - stream.tell() < 32:
        return None
    header = stream.read(8)
    if len(header) != 8:
        return None
    kind, mime_size = struct.unpack('>II', header)
    if mime_size > 128 or mime_size + 24 > end - stream.tell():
        return None
    if stream.read(mime_size).lower() not in (b'', b'image/jpeg', b'image/png', b'image/jpg'):
        return None
    description = int.from_bytes(stream.read(4), 'big')
    if description + 20 > end - stream.tell():
        return None
    stream.seek(description + 16, 1)  # Description, dimensions, depth, palette count.
    length = int.from_bytes(stream.read(4), 'big')
    if 0 < length <= _ART_BYTES and length == end - stream.tell():
        return kind, stream.tell(), length
    return None


def _flac_track(path, stream, info):
    pos = 4
    tags = {}
    picture = None
    comments_seen = False
    for index in range(4096):
        stream.seek(pos)
        header = stream.read(4)
        if len(header) != 4:
            raise ValueError('FLAC 元数据块不完整')
        kind = header[0] & 0x7f
        size = int.from_bytes(header[1:], 'big')
        pos += 4 + size
        if pos > _FLAC_METADATA or pos >= info.st_size or kind == 127:
            raise ValueError('FLAC 元数据无效或缺少音频帧')
        if index == 0:
            if kind != 0 or size != 34:
                raise ValueError('缺少有效的 FLAC STREAMINFO')
            raw = stream.read(34)
            if len(raw) != 34:
                raise ValueError('FLAC STREAMINFO 不完整')
            low, high, packed = struct.unpack_from('>HH6xQ', raw)
            rate = packed >> 44
            channels = ((packed >> 41) & 7) + 1
            bits = ((packed >> 36) & 31) + 1
            samples = packed & ((1 << 36) - 1)
            if not (16 <= low <= high and rate in _RATES and channels in (1, 2)
                    and 4 <= bits <= 32 and 0 < samples <= 0xffffffff):
                raise ValueError('不支持的 FLAC 块大小、采样率、声道、位深或样本数')
        elif kind == 0:
            raise ValueError('FLAC STREAMINFO 重复')
        elif kind == 4 and not comments_seen:
            comments_seen = True
            _vorbis_comments(stream.read(min(size, 512 * 1024)), tags)
        elif kind == 6 and (not picture or picture[0] != 3):
            candidate = _flac_picture(stream, pos)
            if candidate and (not picture or candidate[0] == 3):
                picture = candidate
        if header[0] & 0x80:
            return Track(path, tags.get('title', path.stem), tags.get('artist', ''), tags.get('album', ''),
                         rate, channels, bits, samples / rate, False, picture[1:] if picture else None,
                         (info.st_size, info.st_mtime_ns), 'FLAC')
    raise ValueError('FLAC 元数据块过多')


def inspect_track(path: Path) -> Track:
    path = Path(path).resolve()
    tags = {}
    fmt = data_size = picture = None
    with path.open('rb') as stream:
        info = os.fstat(stream.fileno())
        length = info.st_size
        if path.suffix.lower() in video.SUFFIXES:
            v = video.probe(path)
            codec = video.CODECS[v.codec] + (' + AAC-LC' if v.aac else ' + AC-3' if v.ac3 else '')
            return Track(path, path.stem, codec, '', v.rate, v.channels, 16,
                         v.frames / v.rate, False, stamp=(length, info.st_mtime_ns),
                         container=path.suffix[1:].upper(), video=True, width=v.width,
                         height=v.height, fps=v.count*v.scale/v.duration)
        header = stream.read(12)
        if header[:4] == b'fLaC':
            return _flac_track(path, stream, info)
        if header[:3] == b'ID3' or header[:1] == b'\xff':
            return _mp3_track(path, stream, info, header)
        end = int.from_bytes(header[4:8], 'little') + 8
        if header[:4] != b'RIFF' or header[8:] != b'WAVE' or not 12 <= end <= length:
            raise ValueError('非 WAV / FLAC / MP3 文件或文件不完整')
        budget = 16
        try:
            for tag, pos, size in _chunks(stream, 12, end, 4096):
                if tag == b'fmt ' and data_size is None:
                    if fmt is not None:
                        raise ValueError('WAV 格式块重复')
                    fmt = _format(stream.read(min(size, 40)), size)
                elif tag == b'data' and data_size is None:
                    if not fmt or not size or size % fmt[3]:
                        raise ValueError('WAV 音频数据无效')
                    data_size = size
                elif budget and tag in (b'LIST', b'id3 ', b'ID3 '):
                    budget -= 1
                    try:
                        if tag == b'LIST':
                            _info(stream, pos, size, tags)
                        else:
                            picture = _id3(stream, pos, size, tags) or picture
                    except (ValueError, struct.error):
                        pass  # Optional tags must not prevent playback.
        except struct.error as error:
            raise ValueError('WAV 数据块不完整') from error
    if not data_size:
        raise ValueError('缺少 WAV 音频数据')
    rate, channels, bits, stride, floating = fmt
    return Track(path, tags.get('title', path.stem), tags.get('artist', ''), tags.get('album', ''),
                 rate, channels, bits, data_size / stride / rate, floating, picture,
                 (length, info.st_mtime_ns))


def cover_image(track: Track) -> Image.Image | None:
    """Prefer embedded art; fall back to conventional adjacent JPEG/PNG files."""
    if track.video:
        return None
    candidates = []
    if track._picture:
        candidates.append((track.path, *track._picture))
    for stem in ('cover', 'folder'):
        for extension in ('jpg', 'png', 'jpeg'):
            candidates.append((track.path.parent / f'{stem}.{extension}', 0, _ART_BYTES + 1))
    for path, offset, length in candidates:
        try:
            with path.open('rb') as stream:
                stream.seek(offset)
                raw = stream.read(length)
            if not raw or len(raw) > _ART_BYTES:
                continue
            with Image.open(BytesIO(raw), formats=('JPEG', 'PNG')) as image:
                if image.width * image.height > _ART_PIXELS:
                    continue
                image.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
                return ImageOps.exif_transpose(image).convert('RGB')
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            continue
    return None
