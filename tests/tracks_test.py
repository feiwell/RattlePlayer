"""Track catalog and lazy subtitle reading. No WSL, sound device or window."""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop import tracks


def entry(n, codec, default=0, rate=0, channels=0, lang='', name=''):
    language, title = lang.encode(), name.encode()
    return struct.pack('<7I', n, codec, default, rate, channels, len(language), len(title)) + language + title


def catalog(entries=(), packets=(), default=0):
    header = struct.pack('<4sIII', b'RPT1', default, len(entries), len(packets))
    return header + b''.join(entries) + b''.join(struct.pack('<IQQQI', *p) for p in packets)


class TracksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / '暮色 & 01.mkv'
        self.path.write_bytes(b'abc')

    def parse(self, raw):
        info = self.path.stat()
        return tracks.Catalog(self.path, (info.st_size, info.st_mtime_ns), raw)

    def test_load_and_labels(self):
        raw = catalog([entry(5, 1, 0, 44100, 2), entry(2, 2, 1, 48000, 1, 'zho', '原声'),
                       entry(6, 3, 0, 48000, 6, 'eng', 'Other\ttrack'), entry(8, 4, 1, lang='zh-Hans'),
                       entry(9, 5, lang='eng')], default=2)
        with (patch('desktop.transport._command', return_value=['test-core']) as command,
              patch('desktop.transport._linux_path', return_value='/mnt/d/movie.mkv'),
              patch.object(subprocess, 'CREATE_NO_WINDOW', 0, create=True),
              patch('subprocess.run') as run):
            run.return_value = subprocess.CompletedProcess([], 0, raw)
            c = tracks.load(self.path)
            command.assert_called_once_with('tracks', '/mnt/d/movie.mkv')
            self.assertEqual(run.call_args.kwargs['timeout'], 25)
            self.assertEqual([a.number for a in c.audio], [5, 2, 6])
            self.assertEqual([s.number for s in c.subtitles], [8, 9])
            self.assertEqual(c.default_audio, 2)
            self.assertTrue(c.audio[1].default)
            self.assertEqual(c.audio[1].label, '中文 · 原声 · AAC-LC')
            self.assertEqual(c.audio[2].label, '英语 · Other track · AC-3')
            self.assertEqual(c.subtitles[1].label, '英语 · ASS')
            run.return_value = subprocess.CompletedProcess([], 1, b'')
            with self.assertRaises(ValueError):
                tracks.load(self.path)
            run.side_effect = subprocess.TimeoutExpired('test-core', 25)
            with self.assertRaises(ValueError):
                tracks.load(self.path)

    def test_lazy_text_and_ass(self):
        data = ['{\\an8}<i>山</i><br/>A &amp; B', '云\r\n海',
                r'0,0,Default,,0,0,0,,{\i1}Look, here\Nnow!',
                r'2,0,Default,,0,0,0,,{\p1}m 0 0 l 1 1{\p0}']
        raw = bytearray(b'HEADER')
        packets = []
        for text, times in zip(data, ((1, 1200, 6000), (1, 0, 3001), (2, 1000, 7000), (2, 0, 1000))):
            body = text.encode('utf-8')
            packets.append((*times, len(raw), len(body)))
            raw.extend(body)
        raw.append(0xff)
        packets.append((3, 0, 2000, len(raw)-1, 1))
        self.path.write_bytes(raw)
        c = self.parse(catalog([entry(1, 4), entry(2, 5), entry(3, 4)], packets))
        s = c.timeline(1)
        self.assertEqual(s.path, self.path)
        self.assertEqual(s.at(1), '云\n海')
        self.assertEqual(s.at(3), '云\n海\n山\nA & B')
        self.assertEqual(s.at(4), '山\nA & B')
        self.assertEqual(s.at(6), '')
        self.assertEqual(s.at(2), s.at(3))
        a = c.timeline(2)
        self.assertEqual(a.at(0), '')
        self.assertEqual(a.at(1), 'Look, here\nnow!')
        self.assertEqual(a.at(7), '')
        for number in (3, 99):
            with self.assertRaises(ValueError):
                c.timeline(number)
        self.path.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            c.timeline(1)

    def test_reject_invalid_directory(self):
        sub = entry(2, 4)
        audio = entry(1, 3, 1, 48000, 2)
        self.assertEqual(self.parse(catalog()).audio, ())
        ok = catalog([audio, sub], [(2, 0, 1000, 0, 1)], 1)
        bad = [b'', ok[:-1], ok+b'x', b'junk'+ok[4:], catalog([audio]), catalog([sub], default=2),
               catalog([sub, sub]), catalog([entry(0, 4)]), catalog([entry(1, 6)]),
               catalog([entry(1, 4, 2)]), catalog([entry(1, 4, rate=48000)]),
               catalog([entry(1, 3, 1, 96000, 2)], default=1), catalog([entry(1, 2, 1, 12345, 1)], default=1),
               catalog([entry(1, 1, 1, 48000, 6)], default=1), catalog([entry(1, 4, lang='z'*65)]),
               catalog([entry(1, 4, name='文'*171)]), catalog([entry(i+1, 4) for i in range(65)]),
               struct.pack('<4sIII', b'RPT1', 0, 0, 100001)]
        for packet in ((1, 0, 1000, 0, 1), (2, 0, 0, 0, 1), (2, 1000, 0, 0, 1),
                       (2, 0, 1000, 2, 2), (2, 0, 1000, 0, 0), (2, 0, 1000, 2**64-1, 2)):
            bad.append(catalog([audio, sub], [packet], 1))
        for i, raw in enumerate(bad):
            with self.subTest(case=i), self.assertRaises(ValueError):
                self.parse(raw)

    def test_per_track_limits(self):
        self.path.write_bytes(b'x'*65537)
        for size, count in ((65537, 1), (65536, 65), (1, 50001), (1, 17), (4097, 1)):
            raw = catalog([entry(2, 4)], [(2, 0, 2000, 0, size)]*count)
            with self.subTest(size=size, count=count), self.assertRaises(ValueError):
                self.parse(raw).timeline(2)


if __name__ == '__main__':
    unittest.main()
