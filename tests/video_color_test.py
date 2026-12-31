"""AVC/HEVC colour requests and end-to-end playback of the VUI test patterns."""
from io import BytesIO
import os
from pathlib import Path
import struct
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop.color import Color
from desktop.transport import Transport
from desktop.video import AvcReader, Info, yuv420_image
from mp4_color_vectors import nclx, with_colr
from mkv_color_vectors import _colour, _mkv, _video


QUERY = 0xfffffffc
PATTERNS = ROOT/'tests'/'fixtures'/'color'
AVC_PATTERNS = PATTERNS.parent/'avc-color'


class ColorProtocol(unittest.TestCase):
    def test_one_query_before_prefetch(self):
        # Y=90 Cb=120 Cr=160 at BT.709. The two 10-bit patterns have a
        # neutral signal of 0.5, corresponding to different HDR luminances.
        sdr = bytes([90]*4 + [120, 160])
        hdr = struct.pack('<6H', 502, 502, 502, 502, 512, 512)
        for codec, tags, raw, rgb in ((5, (0, 1, 1, 1), sdr, (144, 71, 69)),
                                      (6, (0, 1, 1, 1), sdr, (144, 71, 69)),
                                      (6, (1, 1, 1, 1), sdr, (140, 77, 75)),
                                      (7, (0, 9, 16, 9), hdr, (193,)*3),
                                      (7, (0, 9, 18, 9), hdr, (167,)*3)):
            with self.subTest(tags=tags):
                info = Info(2, 2, codec, 48000, 0, 2, 24, 2)
                reply = struct.pack('<II4BQQ4I', QUERY, 36, *tags, 1, 1, 0, 0, 0, 0)
                reply += b''.join(struct.pack('<II', i, len(raw))+raw for i in (0, 1, 0))
                proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(reply))
                reader = AvcReader(proc, info)
                try:
                    self.assertEqual(reader.color, Color(*tags))
                    for i, playing in ((0, True), (1, True), (0, False)):
                        self.assertEqual(reader.picture(i, playing).tobytes(), bytes(rgb)*4)
                finally:
                    reader.close()
                self.assertEqual(proc.stdin.getvalue(), struct.pack('<4I', QUERY, 0, 1, 0))

    def test_padded_sdr_rows_reuse_storage_only_after_compositing(self):
        info = Info(2, 2, 7, 48000, 0, 3, 24, 3)
        query, flag = 0xfffffffa, 1 << 29
        meta = struct.pack('<II4BQQ4I', query, 36, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0)
        rgb = bytes([1, 4, 2, 5, 3, 6, 7, 10, 8, 11, 9, 12])
        payloads = [rgb, rgb[::-1], bytes(12)]
        replies = b''.join(struct.pack('<II', flag | (1 << 30) | i, 12)+raw
                           for i, raw in enumerate(payloads))
        proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(meta+replies))
        reader = AvcReader(proc, info, look_ahead=True)
        self.addCleanup(reader.close)
        reader.ahead = 0
        first = reader.picture(0, True)
        storage = reader.spare
        self.assertEqual(len(storage), info.picture_bytes+info.width*2)
        second = reader.picture(1, True)
        self.assertIs(reader.spare, storage)
        self.assertEqual(reader.picture(2, True).tobytes(), bytes(12))
        self.assertEqual(first.tobytes(), bytes(range(1, 13)))
        self.assertEqual(second.tobytes(), bytes(range(12, 0, -1)))

    def test_preview_never_bypasses_hdr_or_gamut_conversion(self):
        for tags in [(0, 9, 1, 9), (0, 1, 16, 1), (1, 1, 18, 1)]:
            reply = struct.pack('<II4BQQ4I', 0xfffffffa, 36, *tags, 1, 1, 0, 0, 0, 0)
            proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(reply))
            reader = AvcReader.connect(lambda: proc, Info(3840, 2160, 7, 48000, 0, 2, 24, 2))
            self.addCleanup(reader.close)
            self.assertTrue(reader.look_ahead)
            self.assertFalse(reader.rgb_lines)
            self.assertEqual(reader.padding, 0)

    def test_invalid_color_reply_always_stops_before_first_picture(self):
        info = Info(2, 2, 7, 48000, 0, 1, 24, 1)
        valid = struct.pack('<II4BQQ4I', QUERY, 36, 1, 9, 16, 9, 1, 1, 0, 0, 0, 0)
        bad = [valid[:i] for i in range(len(valid))]
        bad.extend(struct.pack('<II4BQQ4I', cmd, size, full, 9, 16, 9, 1, 1, 0, 0, 0, 0)
                   for cmd, size, full in ((0, 36, 1), (QUERY, 0, 1), (QUERY, 4, 1),
                                           (QUERY, 0xffffffff, 1), (QUERY, 36, 2)))
        bad.extend(valid[:12]+struct.pack('<QQ4I', *values)
                   for values in ((0, 1, 0, 0, 0, 0), (1, 0, 0, 0, 0, 0),
                                  (1 << 44, 1, 0, 0, 0, 0), (1, 1 << 44, 0, 0, 0, 0),
                                  (1, 1, 1, 0, 1, 0), (1, 1, 0, 1, 0, 1)))
        for reply in bad:
            with self.subTest(reply=reply):
                proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(reply))
                with self.assertRaises(ValueError):
                    AvcReader(proc, info)
                self.assertEqual(proc.stdin.getvalue(), struct.pack('<I', QUERY))

    def test_legacy_avc_and_untagged_hevc_keep_pillow_rounding(self):
        raw = bytes((17, 62, 119, 205, 101, 160))
        expected = yuv420_image(raw, 2, 2).tobytes()
        for codec in (5, 6):
            metadata = struct.pack('<II4BQQ4I', QUERY, 36, 0, 2, 2, 2, 1, 1, 0, 0, 0, 0)
            reply = metadata + struct.pack('<II', 0, len(raw)) + raw
            proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(reply))
            reader = AvcReader(proc, Info(2, 2, codec, 48000, 0, 1, 24, 1))
            self.addCleanup(reader.close)
            self.assertEqual(reader.picture(0, False).tobytes(), expected)
            self.assertEqual(proc.stdin.getvalue(), metadata[:4]+bytes(4))


@unittest.skipUnless(os.name == 'nt', 'Windows desktop + WSL')
class ColorPlayback(unittest.TestCase):
    def wait(self, state, check):
        end = time.monotonic()+12
        while True:
            s = self.player.snapshot()
            if s.state == 'error' or time.monotonic() > end:
                self.fail((s.state, s.error, s.position, s.video_index))
            if s.state == state and check(s):
                return s
            time.sleep(.005)

    def test_avc_priority_and_container_only_color(self):
        # The very same compressed picture and tags travel through two
        # different demuxers. Changing just the range must change the RGB.
        self.player = p = Transport()
        self.addCleanup(p.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name)
        mp4 = (PATTERNS.parent/'Twilight-Slices.mp4').read_bytes()
        mkv = _video('Twilight-Slices.mp4', 7600, 480, 270)
        last = None
        for full, label in ((1, 'BT.709 Full'), (0, 'BT.709')):
            a = path/f'container-{full}.mp4'
            b = path/f'container-{full}.mkv'
            a.write_bytes(with_colr(mp4, nclx(full, 1, 1, 1)))
            b.write_bytes(_mkv(mkv, _colour(full+1, 1, 1, 1), isolated=True))
            images = []
            for file, number in ((a, 0), (b, 2), (b, 3)):
                p.load(file, 0, True, True, audio_number=number)
                shown = self.wait('paused', lambda s: s.video_index == 0)
                self.assertEqual(shown.color_label, label)
                images.append(shown.image.tobytes())
            self.assertEqual(images[0], images[1])
            self.assertEqual(images[1], images[2])
            self.assertNotEqual(last, images[0])
            last = images[0]
        for name, label in (('AVC-Conflict.mp4', 'BT.601 Full'), ('AVC-Untagged.mp4', '')):
            p.load(AVC_PATTERNS/name, 0, True, True)
            self.assertEqual(self.wait('paused', lambda s: s.video_index == 0).color_label, label)

    def test_switch_while_playing_and_seek_through_color_patterns(self):
        # Samples are taken at patch centres. The reference grey steps come
        # from i/7 via BT.2100, L/(L+80) and sRGB for HDR or identity for SDR.
        # Allow a few code values for quantization and HEVC compression.
        pq = (0, 27, 87, 161, 218, 243, 252, 254)
        hlg = (0, 49, 105, 150, 183, 214, 235, 247)
        sdr = tuple(round(i*255/7) for i in range(8))
        # 75% signal bars. For HDR the last five saturate on conversion
        # from linear BT.2020 to BT.709 and tone mapping.
        sdr_bars = [tuple(0 if i & mask else 191 for mask in (2, 4, 1)) for i in range(8)]
        saturated = [(0, 255, 0), (255, 0, 255), (255, 0, 0), (0, 0, 255), (0, 0, 0)]
        pq_bars = [(246, 246, 246), (255, 253, 0), (0, 255, 255)] + saturated
        hlg_bars = [(220, 220, 220), (231, 225, 0), (0, 252, 241)] + saturated
        self.player = p = Transport()
        self.addCleanup(p.close)
        for name, label, greys, bars, count in (
                ('Color-PQ.mp4', 'PQ → SDR', pq, pq_bars, 72),
                ('Color-HLG.mkv', 'HLG → SDR', hlg, hlg_bars, 72),
                ('AVC-709-Full.mp4', 'BT.709 Full', sdr, sdr_bars, 48),
                ('AVC-709-Limited.mkv', 'BT.709', sdr, sdr_bars, 48),
                ('full709.mkv', 'BT.709 Full', sdr, sdr_bars, 24),
                ('limited709.mp4', 'BT.709', sdr, sdr_bars, 24),
                ('full.mp4', 'Full', sdr, sdr_bars, 24)):
            with self.subTest(name=name):
                folder = AVC_PATTERNS if name.startswith('AVC-') else PATTERNS
                p.load(folder/name, 0, True, True)
                first = self.wait('paused', lambda s: s.video_index == 0)
                self.assertEqual((first.color_label, first.image.size), (label, (384, 216)))
                for i, level in enumerate(greys):
                    for channel in first.image.getpixel((24+48*i, 136)):
                        self.assertAlmostEqual(channel, level, delta=5)
                    bar = first.image.getpixel((24+48*i, 56))
                    for channel, reference in zip(bar, bars[i]):
                        self.assertAlmostEqual(channel, reference, delta=5)
                p.seek(.5)
                mid = self.wait('paused', lambda s: s.video_index == count//2)
                self.assertEqual(mid.color_label, label)
                self.assertNotEqual(mid.image.tobytes(), first.image.tobytes())
                p.seek(0)
                back = self.wait('paused', lambda s: s.video_index == 0)
                self.assertEqual(back.image.tobytes(), first.image.tobytes())
                p.pause(False)
                moving = self.wait('playing', lambda s: s.video_index >= 2)
                self.assertEqual(moving.color_label, label)
        end = self.wait('ended', lambda s: s.video_index == 23)
        self.assertEqual((end.position, end.color_label), (48000, 'Full'))


if __name__ == '__main__':
    unittest.main()
