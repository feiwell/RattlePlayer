"""Synthetic MPEG-1 Layer III headers and tags; no device, codec or personal media."""
from io import BytesIO
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.app import scan
from desktop.media import inspect_track, cover_image
from desktop.session import Mark, Session
from desktop.view import format_label
from scripts.playlist import Playlist


def frame(rate=44100, index=9, mode=0, pad=0, extra=b''):
    kbps = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)[index]
    third = index << 4 | (44100, 48000, 32000).index(rate) << 2 | pad << 1
    side = 17 if mode >> 6 == 3 else 32
    raw = bytes((255, 251, third, mode)) + bytes(side) + extra
    return raw.ljust(144000 * kbps // rate + pad, b'\0')


def carrier(name=b'Xing', codec=b'LAME', delay=576, padding=768, flags=15, mode=0):
    # Intentionally advertise an incorrect frame count to catch trusting Xing.
    options = (struct.pack('>I', 123), bytes(4), bytes(100), bytes(4))
    data = name + struct.pack('>I', flags) + b''.join(x for i, x in enumerate(options) if flags & (1 << i))
    data += codec + bytes(17) + (delay << 12 | padding).to_bytes(3, 'big')
    return frame(index=10, mode=mode, extra=data)


def syncsafe(n):
    return bytes((n >> k) & 127 for k in (21, 14, 7, 0))


def id3(ver, fields, footer=False):
    body = bytearray()
    for name, data in fields:
        n = len(data)
        if ver == 2:
            body += name + n.to_bytes(3, 'big')
        else:
            body += name + (syncsafe(n) if ver == 4 else n.to_bytes(4, 'big')) + bytes(2)
        body += data
    tag = bytes((ver, 0, 16 if footer else 0)) + syncsafe(len(body))
    return b'ID3' + tag + body + (b'3DI' + tag if footer else b'')


class Mp3DesktopTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / '本地 样本.MP3'

    def inspect(self, data):
        self.path.write_bytes(data)
        return inspect_track(self.path)

    def test_rates_modes_bitrates_padding(self):
        for rate in (32000, 44100, 48000):
            for mode in (0, 0x40, 0x60, 0x80, 0xc0):
                with self.subTest(rate=rate, mode=mode):
                    data = b''.join(frame(rate, idx, mode, idx % 2) for idx in range(1, 15))
                    track = self.inspect(data)
                    self.assertEqual((track.rate, track.channels, track.container, track.title),
                                     (rate, 1 if mode == 0xc0 else 2, 'MP3', self.path.stem))
                    self.assertEqual(round(track.seconds * rate), 1152 * 14)
        label = format_label(self.inspect(frame() + frame(index=11, pad=1)))
        self.assertIn('MP3  160 kbps', label)
        self.assertNotIn('bit', label)
        self.assertIn('44.1 kHz', label)
        self.assertIn('Stereo', label)

    def test_xing_info_gapless(self):
        for name in (b'Xing', b'Info'):
            for mode in (0xc0, 0x60):
                for flags in range(16):
                    for codec in (b'LAME', b'Lavc', b'Lavf'):
                        data = carrier(name, codec, flags=flags, mode=mode) + frame(mode=mode) * 6
                        t = self.inspect(data)
                        self.assertEqual((round(t.seconds * t.rate), t.kbps), (6*1152 - 576 - 768, 128))

    def test_protected_frame(self):
        protected = b'\xff\xfa\x94\x00\x70\x5a' + bytes(378)
        t = self.inspect(protected + frame(48000))
        self.assertEqual((t.rate, t.kbps, round(t.seconds * t.rate)), (48000, 128, 2304))
        with self.assertRaisesRegex(ValueError, 'CRC'):
            self.inspect(protected[:5] + b'\x5b' + protected[6:])

    def test_invalid_or_no_gapless_info(self):
        for head in (carrier(codec=b'Test'), carrier(padding=528), carrier(delay=1536),
                     carrier(delay=4095, padding=4095), frame(index=1, extra=b'Xing\0\0\0\x0f')):
            t = self.inspect(head + frame() * 2)
            self.assertEqual(round(t.seconds*t.rate), 2304)
        t = self.inspect(carrier(padding=529) + frame() * 2)
        self.assertEqual(round(t.seconds*t.rate), 2304 - 576 - 529)
        t = self.inspect(frame() + carrier())  # Only the first frame may be a carrier.
        self.assertEqual(round(t.seconds*t.rate), 2304)

    def test_versions_art_and_fallback(self):
        art = BytesIO()
        Image.new('RGB', (2, 2), 'red').save(art, 'PNG')
        v1 = b'TAG' + b'Old title'.ljust(30) + b'Artist'.ljust(30) + b'Album'.ljust(30) + bytes(35)
        self.assertEqual(self.inspect(frame() + v1).title, 'Old title')
        for version in (2, 3, 4):
            fields = [(b'TT2' if version == 2 else b'TIT2', b'\x01' + '新歌'.encode('utf-16')),
                      (b'PIC' if version == 2 else b'APIC',
                       (b'\x00PNG' if version == 2 else b'\x00image/png\x00') + b'\x03' + b'a'*150 + b'\x00' + art.getvalue())]
            with patch('desktop.media.Image.open', side_effect=AssertionError('eager artwork')):
                t = self.inspect(id3(version, fields, version == 4) + frame() + v1)
            self.assertEqual((t.title, t.artist, t.album), ('新歌', 'Artist', 'Album'))
            self.assertEqual(cover_image(t).getpixel((0, 0)), (255, 0, 0))
            self.assertEqual(round(t.seconds*t.rate), 1152)

    def test_bad_header_discontinuities(self):
        raw = frame()
        for data in (b'', b'\xff', b'ID3', b'ID3\x04\0\0\x80\0\0\0' + raw,
                     id3(1, []) + raw, id3(4, []) + id3(3, []) + raw, id3(2, []),
                     raw + b'\xff', raw + b'\0' + raw, raw[:-1], raw + raw[:-1], carrier(),
                     raw + frame(32000), raw + frame(mode=0xc0), frame(mode=0x50), frame(mode=0x70),
                     b'\xff\xfa' + raw[2:], b'\xff\xf3' + raw[2:], b'\xff\xfd' + raw[2:],
                     b'\xff\xfb\x00' + raw[3:], b'\xff\xfb\xf0' + raw[3:], b'\xff\xfb\x9c' + raw[3:]):
            with self.subTest(size=len(data), head=data[:10]), self.assertRaises(ValueError):
                self.inspect(data)
        with patch('desktop.media._MP3_LIMIT', len(raw)):
            self.inspect(raw)
            with self.assertRaises(ValueError):
                self.inspect(raw * 2)

    def test_queue_and_resume(self):
        self.inspect(carrier() + frame() * 40)
        wav = self.path.with_suffix('.wav')
        with wave.open(str(wav), 'wb') as f:
            f.setparams((1, 2, 44100, 4, 'NONE', 'NONE'))
            f.writeframes(bytes(8))
        tracks, errors = scan([wav, self.path, self.path.with_suffix('.aac')])
        self.assertEqual(len(errors), 1)
        self.assertEqual([t.container for t in tracks], ['WAV', 'MP3'])
        session = Session()
        queue = Playlist(tracks)
        queue.index = 1
        session.capture(queue, 44100)
        session.remember(Mark.at(queue.path, 44100))
        path = self.path.with_suffix('.json')
        session.save(path)
        restored = Session.read(path)
        q, pos, skipped = restored.restore()
        self.assertEqual((q.path, pos, skipped), (tracks[1], 44100, 0))
        self.assertEqual(restored.history[0].resume(q.path), 44100)


if __name__ == '__main__':
    unittest.main()
