"""Bounded, local-only desktop session data. Never cache PCM or cover art."""
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from scripts.playlist import Playlist
from .media import SUFFIXES, inspect_track


MAX_TRACKS = 2000
MAX_HISTORY = 50
MAX_BYTES = 4 * 1024 * 1024


def location():
    base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
    return base / 'RattlePlayer' / 'session.json'


def _path(value):
    if not isinstance(value, str) or not value.isprintable() or len(value) > 32767:
        return None
    path = Path(value)
    if not path.is_absolute() or path.suffix.lower() not in SUFFIXES:
        return None
    if os.name == 'nt' and (len(path.drive) != 2 or ':' in value[2:]):
        return None
    return path


def _int(value, limit, default=0):
    return value if type(value) is int and 0 <= value <= limit else default


@dataclass(frozen=True)
class Mark:
    path: Path
    title: str
    stamp: tuple[int, int]
    frame: int
    rate: int

    @classmethod
    def at(cls, track, frame):
        return cls(track.path, track.title, track.stamp, frame, track.rate)

    def resume(self, track):
        if (self.path == track.path and self.stamp == track.stamp and self.rate == track.rate
                and 0 < self.frame < round(track.seconds * track.rate)):
            return self.frame
        return 0

    def data(self):
        return dict(path=str(self.path), title=self.title, stamp=self.stamp, frame=self.frame, rate=self.rate)

    @classmethod
    def parse(cls, obj):
        if not isinstance(obj, dict):
            return None
        path, title, stamp = _path(obj.get('path')), obj.get('title'), obj.get('stamp')
        rate = _int(obj.get('rate'), 96000)
        if (not path or not rate or not isinstance(title, str) or not title.isprintable()
                or not isinstance(stamp, list) or len(stamp) != 2
                or not all(type(i) is int for i in stamp)):
            return None
        return cls(path, title[:256], tuple(stamp), _int(obj.get('frame'), 0xffffffff), rate)


@dataclass
class Session:
    volume: int = 65
    muted: bool = False
    mode: int = 0
    shuffle: bool = False
    paths: list = field(default_factory=list)
    order: list = field(default_factory=list)
    index: int = 0
    current: Mark | None = None
    history: list = field(default_factory=list)

    def remember(self, mark):
        self.history[:] = [mark] + [e for e in self.history if e.path != mark.path][:MAX_HISTORY-1]

    def capture(self, queue, frame):
        self.mode, self.shuffle = queue.mode, queue.shuffle
        self.current = Mark.at(queue.path, frame) if queue.order else None
        # Keep duplicates and the exact shuffle permutation. For huge queues
        # retain a window containing the current item, not just the first rows.
        first = max(0, queue.index - MAX_TRACKS + 1)
        rows = queue.order[first:first+MAX_TRACKS]
        slots = sorted(rows)
        mapping = {slot: i for i, slot in enumerate(slots)}
        self.paths = [queue.paths[slot].path for slot in slots]
        self.order = [mapping[slot] for slot in rows]
        self.index = queue.index - first

    def restore(self):
        """Inspect files in a worker. Missing entries never inherit another track's offset."""
        valid, mapping = [], {}
        for i, path in enumerate(self.paths):
            try:
                track = inspect_track(path)
            except (OSError, ValueError):
                continue
            mapping[i] = len(valid)
            valid.append(track)
        queue = Playlist(valid)
        queue.order = [mapping[i] for i in self.order if i in mapping]
        queue.index = min(sum(i in mapping for i in self.order[:self.index]), max(0, len(valid)-1))
        frame = 0
        if valid and self.order[self.index] in mapping and self.current:
            frame = self.current.resume(queue.path)
        return queue, frame, len(self.paths) - len(valid)

    @classmethod
    def read(cls, path):
        try:
            with path.open('rb') as f:
                raw = f.read(MAX_BYTES+1)
            if len(raw) > MAX_BYTES:
                return cls()
            data = json.loads(raw.decode('utf-8'))
        except (OSError, ValueError, RecursionError):
            return cls()
        if not isinstance(data, dict) or data.get('version') != 1:
            return cls()
        session = cls(_int(data.get('volume'), 100, 65), data.get('muted') is True,
                      _int(data.get('mode'), 2), data.get('shuffle') is True)
        paths, order = data.get('paths'), data.get('order')
        if (isinstance(paths, list) and 0 < len(paths) <= MAX_TRACKS and isinstance(order, list)
                and len(paths) == len(order) and all(type(i) is int for i in order)
                and sorted(order) == list(range(len(paths)))):
            parsed = [_path(p) for p in paths]
            if all(parsed):
                session.paths, session.order = parsed, order
                session.index = _int(data.get('index'), len(paths)-1)
                session.current = Mark.parse(data.get('current'))
        history = data.get('history')
        if isinstance(history, list):
            for entry in reversed(history[:MAX_HISTORY]):
                mark = Mark.parse(entry)
                if mark:
                    session.remember(mark)
        return session

    def save(self, path):
        data = dict(version=1, volume=self.volume, muted=self.muted, mode=self.mode,
                    shuffle=self.shuffle, paths=list(map(str, self.paths)), order=self.order,
                    index=self.index, current=self.current.data() if self.current else None,
                    history=[entry.data() for entry in self.history])
        raw = json.dumps(data, ensure_ascii=False).encode('utf-8')
        if len(raw) > MAX_BYTES:
            raise OSError('播放记录过大')
        path.parent.mkdir(parents=True, exist_ok=True)
        f = NamedTemporaryFile(dir=path.parent, delete=False)
        temp = Path(f.name)
        try:
            with f:
                f.write(raw)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
