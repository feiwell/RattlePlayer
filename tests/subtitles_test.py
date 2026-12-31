"""Local-only subtitle decoding, selection and random access."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop import subtitles


SRT = '1\r\n00:00:00,010 --> 00:00:01,011\r\n暮色航线\r\n'
ASS = ('[Script Info]\nTitle: ignored\n[Events]\n'
       'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
       'Comment: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,ignored\n'
       r'Dialogue: 0,0:00:00.12,0:00:01.23,Default,,0,0,0,,{\an8\pos(7,9)}夕阳,远山\N小船\h出发'
       '\n[V4+ Styles]\nFormat: Name, Fontname\n')


class SubtitlesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.movie = Path(tmp.name)/'第一集 01 & 02.cut.mkv'

    def file(self, text, ext='.srt', encoding='utf-8'):
        path = self.movie.with_suffix(ext)
        path.write_bytes(text.encode(encoding) if isinstance(text, str) else text)
        return path

    def test_srt_encodings_and_boundaries(self):
        for encoding in ('utf-8', 'utf-8-sig', 'utf-16', 'gb18030'):
            with self.subTest(encoding=encoding):
                path = self.file(SRT, '.SRT', encoding)
                track = subtitles.load(path)
                self.assertEqual(track.path, path)
                for ms in (-5, 0, 9, 1011, 1010, 10, 4200, 11):
                    self.assertEqual(track.at(ms), '暮色航线' if 10 <= ms < 1011 else '')
        be = b'\xfe\xff' + SRT.encode('utf-16-be')
        self.assertEqual(subtitles.load(self.file(be)).at(10), '暮色航线')

    def test_srt_overlaps_seeks_order_and_markup(self):
        text = ('00:00:01,000 --> 00:00:02,000\nLater\n\n'
                '00:00:00.0 --> 00:00:05.00 X1:20 X2:40\n'
                '{\\an8}<font color="red"><i>A &amp; B</i></font>\n<b>C</b><br/>D\n\n'
                '00:00:01,000 --> 00:00:03,000\nSame time\n'
                '4\n00:00:02,000 --> 00:00:02,001\nOne ms')
        s = subtitles.load(self.file(text))
        base = 'A & B\nC\nD'
        self.assertEqual(s.at(2000), base + '\nSame time\nOne ms')
        self.assertEqual(s.at(1000), base + '\nLater\nSame time')
        self.assertEqual(s.at(2001), base + '\nSame time')
        self.assertEqual(s.at(4999), base)
        self.assertEqual(s.at(5000), '')

    def test_ass_events_format_and_drawing(self):
        track = subtitles.load(self.file(ASS, '.ASS'))
        for ms in (119, 120, 121, 1229, 1230, 0):
            self.assertEqual(track.at(ms), '夕阳,远山\n小船 出发' if 120 <= ms < 1230 else '')
        text = ('[events]\nFormat: End, Text, Start\n'
                r'Dialogue: 0:01:00.00,{\p1}m 0 0 l 4 8{\c&HFFF&} l 0 9{\p0}A,B\nC,0:00:00.01' '\n'
                r'Dialogue: 0:01:00.00,{\p1}m 0 0,0:00:00.00' '\n'
                r'Dialogue: 0:01:00.00,{\p1}m 0 0{\r}D,0:00:00.02')
        track = subtitles.load(self.file(text, '.ass'))
        self.assertEqual(track.at(0), '')
        self.assertEqual(track.at(10), 'A,B\nC')
        self.assertEqual(track.at(30), 'A,B\nC\nD')
        self.assertEqual(track.at(60000), '')

    def test_discovery_fallback_and_priority(self):
        self.file(SRT, '.en.srt')
        self.assertIsNone(subtitles.discover(self.movie))
        ass = self.file(ASS, '.ass')
        self.assertEqual(subtitles.discover(self.movie).path, ass)
        srt = self.file(SRT)
        self.assertEqual(subtitles.discover(self.movie).path, srt)
        self.file('broken')
        self.assertEqual(subtitles.discover(self.movie).path, ass)
        self.file('broken', '.ass')
        with self.assertRaises(ValueError):
            subtitles.discover(self.movie)

    def test_bad_files(self):
        bad = ('', b'\xff\xfe\x80', b'\xff', SRT + '\0', SRT.replace('00:00:00', '00:00:60'),
               SRT.replace('01,011', '00,010'), SRT.replace('01,011', '00,009'),
               'x' * (subtitles.MAX_BYTES+1), SRT + 'a'*17000, SRT + 'x'*4097,
               (SRT + '\r\n') * (subtitles.MAX_OVERLAP + 1))
        for i, text in enumerate(bad):
            with self.subTest(case=i), self.assertRaises(ValueError):
                subtitles.load(self.file(text))
        with self.assertRaises(ValueError):
            subtitles.load(self.file(SRT, '.txt'))
        with self.assertRaises(ValueError):
            subtitles.load(self.file('[Events]\nFormat: end, end, start, text', '.ass'))

    def test_large_random_access_and_limit(self):
        # One long-lived cue overlaps thousands of short cues, not a reason
        # to scan the entire prefix at every frame or backwards seek.
        def cues(count):
            yield 0, 1000000, 'A'
            for i in range(count-1):
                yield i*2, i*2 + 1, str(i)
        track = subtitles.Timeline(self.movie, cues(subtitles.MAX_CUES))
        for i in (49998, 3, 8192, 0, 42981):
            self.assertEqual(track.at(i*2), 'A\n' + str(i))
            self.assertEqual(track.at(i*2 + 1), 'A')
        with self.assertRaises(ValueError):
            subtitles.Timeline(self.movie, cues(subtitles.MAX_CUES+1))


if __name__ == '__main__':
    unittest.main()
