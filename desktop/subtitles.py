"""Bounded SRT / ASS text sidecars, indexed by playback time in milliseconds."""
from bisect import bisect_right
from html import unescape
from io import StringIO
from pathlib import Path
import re


SUFFIXES = ('.srt', '.ass')
MAX_BYTES = 4 * 1024 * 1024
MAX_CUES = 50000
MAX_TEXT = 4096
MAX_OVERLAP = 16
_CLOCK = r'[0-9]{1,3}:[0-5][0-9]:[0-5][0-9][,.][0-9]{1,3}'
_TIME = re.compile(_CLOCK)
_RANGE = re.compile(rf'({_CLOCK})\s*-->\s*({_CLOCK})(?:\s+.*)?')
_TAG = re.compile(r'</?(?:i|b|u|s|font|span)(?:\s[^<>]{0,510})?>', re.I)
_BREAK = re.compile(r'<br\s*/?>', re.I)
_SRT_OVERRIDE = re.compile(r'\{\\[^{}]*\}')
_OVERRIDE = re.compile(r'\{([^{}]*)\}')
_DRAWING = re.compile(r'\\(?:p\s*([0-9]+)|r)')


class Timeline:
    """Store active text references at each change, not copies of joined strings."""
    def __init__(self, path, cues):
        self.path = path
        events = []
        for start, end, text in cues:
            if start >= end or not text:
                continue
            if len(events) >= 2*MAX_CUES:
                raise ValueError('字幕条目超过 50000 条')
            index = len(events)//2
            events.append((start, True, index, text))
            events.append((end, False, index, ''))
        if not events:
            raise ValueError('没有可用的字幕文本，请检查格式和时间码')

        # End before start at the same time gives [start, end). Ties among
        # starts retain file order; a long cue can outlive many shorter ones.
        events.sort()
        active = {}
        self._times = []
        self._lines = []
        for i, (ms, start, index, text) in enumerate(events):
            if start:
                active[index] = text
                if len(active) > MAX_OVERLAP or sum(map(len, active.values())) + len(active)-1 > MAX_TEXT:
                    raise ValueError('同一时刻的字幕文本过长或重叠过多')
            else:
                del active[index]
            if i+1 == len(events) or events[i+1][0] != ms:
                self._times.append(ms)
                self._lines.append(tuple(active.values()))

    def at(self, ms: int) -> str:
        index = bisect_right(self._times, ms)-1
        return '\n'.join(self._lines[index]) if index >= 0 else ''


def _milliseconds(value):
    hours, minutes, seconds = value.replace(',', '.').split(':')
    whole, fraction = seconds.split('.')
    return ((int(hours)*60 + int(minutes))*60 + int(whole))*1000 + int(fraction.ljust(3, '0'))


def _srt(lines):
    times = None
    body = []
    for line in lines:
        match = _RANGE.fullmatch(line)
        if match or not line:
            if times and body:
                # Accept numbered records missing the separating blank line.
                if match and len(body) > 1 and body[-1].isdecimal():
                    body.pop()
                yield times[0], times[1], '\n'.join(body).strip()
            times = tuple(map(_milliseconds, match.groups())) if match else None
            body = []
        elif times:
            if len(body) >= MAX_TEXT:
                raise ValueError('字幕段落过长')
            plain = _TAG.sub('', _BREAK.sub('\n', _SRT_OVERRIDE.sub('', line)))
            body.append(unescape(plain).strip())
    if times and body:
        yield times[0], times[1], '\n'.join(body).strip()


def _ass_text(text):
    # An ASS drawing can span several override blocks. Do not display its
    # vector commands as dialogue, or treat \pos and \pbo as drawing modes.
    parts = []
    cursor = 0
    drawing = False
    for match in _OVERRIDE.finditer(text):
        if not drawing:
            parts.append(text[cursor:match.start()])
        for switch in _DRAWING.finditer(match[1]):
            drawing = bool((switch[1] or '').strip('0'))
        cursor = match.end()
    if not drawing:
        parts.append(text[cursor:])
    return ''.join(parts).replace(r'\N', '\n').replace(r'\n', '\n').replace(r'\h', ' ').strip()


def _ass(lines):
    events = False
    fields = []
    for line in lines:
        if line.startswith('[') and line.endswith(']'):
            events = line.casefold() == '[events]'
            fields = 'layer start end style name marginl marginr marginv effect text'.split()
            continue
        if not events:
            continue
        kind, _, content = line.partition(':')
        kind = kind.strip().casefold()
        if kind == 'format':
            fields = [field.strip().casefold() for field in content.split(',')]
            if len(fields) > 64 or any(fields.count(key) != 1 for key in ('start', 'end', 'text')):
                raise ValueError('ASS 字幕缺少有效的 Start、End 或 Text 列')
        elif kind == 'dialogue':
            # Only Text may contain commas. Split the fields on either side
            # separately so custom Format lines can also put Text in the middle.
            pos = fields.index('text')
            row = content.split(',', pos)
            row = row[:-1] + row[-1].rsplit(',', len(fields)-1-pos)
            if len(row) != len(fields):
                continue
            start, end = (row[fields.index(key)].strip() for key in ('start', 'end'))
            if _TIME.fullmatch(start) and _TIME.fullmatch(end):
                yield _milliseconds(start), _milliseconds(end), _ass_text(row[pos])


def _lines(raw):
    try:
        if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
            text = raw.decode('utf-16')
        elif raw.startswith(b'\xef\xbb\xbf'):
            text = raw.decode('utf-8-sig')
        else:
            try:
                text = raw.decode('utf-8')
            except UnicodeDecodeError:
                text = raw.decode('gb18030')
    except UnicodeError as error:
        raise ValueError('无法解码字幕，请使用 UTF-8、带 BOM 的 UTF-16 或 GB18030') from error
    if '\x00' in text:
        raise ValueError('字幕含有无效字符')
    for line in StringIO(text, newline=None):
        if len(line) > 16384:
            raise ValueError('字幕单行过长')
        yield line.strip()


def load(path: Path) -> Timeline:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in SUFFIXES:
        raise ValueError('请选择 SRT 或 ASS 字幕文件')
    with path.open('rb') as stream:
        raw = stream.read(MAX_BYTES+1)
    if len(raw) > MAX_BYTES:
        raise ValueError('字幕文件超过 4 MiB')
    parse = _srt if suffix == '.srt' else _ass
    return Timeline(path, parse(_lines(raw)))


def discover(video: Path) -> Timeline | None:
    """Prefer a usable same-stem SRT, then an ASS. Never scan the directory."""
    failure = None
    for suffix in SUFFIXES:
        try:
            return load(Path(video).with_suffix(suffix))
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            failure = error
    if failure:
        raise failure
    return None
