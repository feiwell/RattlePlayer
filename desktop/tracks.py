"""RPT1 Matroska track directory. Read text payloads only on selection."""
from dataclasses import dataclass
from html import unescape
import os
from pathlib import Path
import struct
import subprocess

from . import subtitles


_HEADER = struct.Struct('<4sIII')
_ENTRY = struct.Struct('<IIIIIII')
_PACKET = struct.Struct('<IQQQI')
_CODECS = {1: 'PCM16LE', 2: 'AAC-LC', 3: 'AC-3', 4: 'UTF-8', 5: 'ASS'}
_RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 88200, 96000)
_LANGUAGES = {'zh': '中文', 'chi': '中文', 'zho': '中文', 'en': '英语', 'eng': '英语',
              'ja': '日语', 'jpn': '日语', 'ko': '韩语', 'kor': '韩语', 'und': ''}
_INVALID = '无效的 MKV 轨道目录'
_CHANGED = '视频文件已改变，请重新打开'


def _stamp(info):
    return info.st_size, info.st_mtime_ns


def _name(raw):
    # File metadata is displayed in a native menu. Strip control characters.
    text = raw.decode('utf-8', errors='replace')
    return ' '.join(''.join(c if c.isprintable() else ' ' for c in text).split())


@dataclass(frozen=True)
class Entry:
    number: int
    codec: int
    default: bool
    rate: int
    channels: int
    language: str
    name: str

    @property
    def codec_name(self):
        return _CODECS[self.codec]

    @property
    def label(self):
        base = self.language.split('-', 1)[0].lower()
        language = _LANGUAGES.get(base, self.language[:16])
        name = self.name if len(self.name) <= 32 else self.name[:31]+'…'
        return ' · '.join(dict.fromkeys(part for part in (language, name, _CODECS[self.codec]) if part))


def _text(raw, codec):
    try:
        value = raw.decode('utf-8-sig').strip()
    except UnicodeDecodeError as exc:
        raise ValueError('内嵌字幕不是有效的 UTF-8 文本') from exc
    if '\x00' in value:
        raise ValueError('内嵌字幕含有无效字符')
    if codec == 5:
        # Matroska omits Start and End in ASS. ReadOrder, Layer, Style, Name,
        # margins and Effect occupy the first eight fields. Text can contain commas.
        fields = value.split(',', 8)
        if len(fields) != 9:
            return ''
        return subtitles._ass_text(fields[8])
    plain = subtitles._SRT_OVERRIDE.sub('', value)
    plain = subtitles._TAG.sub('', subtitles._BREAK.sub('\n', plain))
    return unescape(plain).replace('\r\n', '\n').replace('\r', '\n').strip()


class Catalog:
    def __init__(self, path, stamp, raw):
        if len(raw) < _HEADER.size:
            raise ValueError(_INVALID)
        magic, default, count, packets = _HEADER.unpack_from(raw)
        if magic != b'RPT1' or count > 64 or packets > 100000:
            raise ValueError(_INVALID)
        pos = _HEADER.size
        end = len(raw) - packets*_PACKET.size
        entries = {}
        self._packets = {}
        for _ in range(count):
            if pos+_ENTRY.size > end:
                raise ValueError(_INVALID)
            n, codec, flag, rate, channels, lang, name = _ENTRY.unpack_from(raw, pos)
            pos += _ENTRY.size
            if (not n or n in entries or codec not in _CODECS or flag > 1
                    or lang > 64 or name > 512 or pos+lang+name > end):
                raise ValueError(_INVALID)
            if codec in (4, 5):
                if rate or channels:
                    raise ValueError(_INVALID)
                self._packets[n] = []
            elif codec == 3:
                if rate not in (32000, 44100, 48000) or not 1 <= channels <= 6:
                    raise ValueError(_INVALID)
            elif rate not in _RATES or not 1 <= channels <= 2:
                raise ValueError(_INVALID)
            entries[n] = Entry(n, codec, bool(flag), rate, channels,
                               _name(raw[pos:pos+lang]), _name(raw[pos+lang:pos+lang+name]))
            pos += lang+name
        self.audio = tuple(t for t in entries.values() if t.number not in self._packets)
        self.subtitles = tuple(t for t in entries.values() if t.number in self._packets)
        allowed = {t.number for t in self.audio} or {0}
        if pos != end or default not in allowed:
            raise ValueError(_INVALID)
        self.default_audio = default
        self.path = path
        self._stamp = stamp
        for n, start, stop, offset, size in _PACKET.iter_unpack(memoryview(raw)[pos:]):
            if (n not in self._packets or start >= stop or not 0 < size <= 65536
                    or offset+size > stamp[0]):
                raise ValueError(_INVALID)
            self._packets[n].append((start, stop, offset, size))

    def timeline(self, number: int) -> subtitles.Timeline:
        if number not in self._packets:
            raise ValueError('没有此内嵌字幕轨')
        packets = self._packets[number]
        if len(packets) > subtitles.MAX_CUES or sum(p[3] for p in packets) > subtitles.MAX_BYTES:
            raise ValueError('内嵌字幕超过 50000 条或 4 MiB')
        codec = next(s.codec for s in self.subtitles if s.number == number)

        def cues(stream):
            for start, stop, offset, size in packets:
                stream.seek(offset)
                raw = stream.read(size)
                if len(raw) != size:
                    raise ValueError(_CHANGED)
                # At integer millisecond queries, [ceil(a), ceil(b)) selects
                # exactly the same instants as the original microsecond interval.
                yield (start+999)//1000, (stop+999)//1000, _text(raw, codec)

        with self.path.open('rb') as stream:
            if _stamp(os.fstat(stream.fileno())) != self._stamp:
                raise ValueError(_CHANGED)
            return subtitles.Timeline(self.path, cues(stream))


def load(path: Path) -> Catalog:
    from .transport import ROOT, _command, _linux_path
    path = Path(path)
    stamp = _stamp(path.stat())
    try:
        result = subprocess.run(_command('tracks', _linux_path(path)), cwd=ROOT,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW, timeout=25)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError('无法读取 MKV 轨道，请检查 Ubuntu 和播放核心') from exc
    if result.returncode:
        raise ValueError('无法读取 MKV 轨道目录')
    if _stamp(path.stat()) != stamp:
        raise ValueError(_CHANGED)
    return Catalog(path, stamp, result.stdout)
