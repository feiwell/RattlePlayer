"""Desktop metadata tests, no audio device, WSL or UI required."""
from io import BytesIO
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.media import cover_image, inspect_track
from check import chunk, extensible, fmt, riff


def png(color):
    out = BytesIO()
    Image.new('RGBA', (5, 4), color).save(out, 'PNG')
    return out.getvalue()


def syncsafe(n):
    return bytes((n >> shift) & 127 for shift in (21, 14, 7, 0))


def id3(version, frames):
    payload = bytearray()
    for key, data in frames:
        n = syncsafe(len(data)) if version == 4 else struct.pack('>I', len(data))
        payload.extend(key + n + b'\0\0' + data)
    return chunk(b'id3 ', b'ID3' + bytes([version, 0, 0]) + syncsafe(len(payload)) + payload)


class MediaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / '我的 track.wav'
        self.data = chunk(b'data', bytes(960 * 4))

    def inspect(self, body):
        self.path.write_bytes(riff(body))
        return inspect_track(self.path)

    def test_defaults_and_first_data(self):
        track = self.inspect(fmt() + self.data + chunk(b'data', bytes(4)))
        self.assertEqual((track.path, track.title, track.artist, track.album),
                         (self.path, '我的 track', '', ''))
        self.assertEqual((track.rate, track.bits, track.channels, track.floating, track.seconds),
                         (48000, 16, 2, False, 0.02))
        self.assertIsNone(cover_image(track))

    def test_info_after_audio(self):
        info = (b'INFO' + chunk(b'INAM', '测试曲目\0'.encode()) + chunk(b'IPRD', b'One\nTwo\0')
                + chunk(b'IART', '中文作者\0'.encode('gb18030')))
        track = self.inspect(fmt(1, 8000, 8) + chunk(b'data', b'abc') + chunk(b'LIST', info))
        self.assertEqual((track.title, track.artist, track.album), ('测试曲目', '中文作者', 'One Two'))
        self.assertEqual(track.seconds, 3 / 8000)

    def test_lazy_front_art(self):
        for version in (3, 4):
            frames = [(b'TIT2', b'\x01' + '封面'.encode('utf-16')),
                      (b'TPE1', b'\x03Artist'), (b'TALB', b'\0Record'),
                      (b'APIC', b'\0image/png\0\x04\0' + png('red')),
                      (b'APIC', b'\x01image/png\0\x03' + ('ABC' * 20 + '\0').encode('utf-16') + png('blue'))]
            with patch('desktop.media.Image.open', side_effect=AssertionError('not lazy')):
                track = self.inspect(fmt() + id3(version, frames) + self.data)
            self.assertEqual((track.title, track.artist, track.album), ('封面', 'Artist', 'Record'))
            image = cover_image(track)
            self.assertEqual((image.mode, image.size, image.getpixel((0, 0))), ('RGB', (5, 4), (0, 0, 255)))

    def test_bad_art_falls_back(self):
        track = self.inspect(fmt() + self.data + id3(4, [(b'APIC', b'\0image/jpeg\0\x03\0bad')]))
        self.assertIsNone(cover_image(track))
        self.path.with_name('cover.jpg').write_bytes(b'bad')
        self.path.with_name('folder.png').write_bytes(png('red'))
        self.assertEqual(cover_image(track).getpixel((0, 0)), (255, 0, 0))
        with patch('desktop.media._ART_BYTES', 10):
            self.assertIsNone(cover_image(track))
        with patch('desktop.media._ART_PIXELS', 10):
            self.assertIsNone(cover_image(track))

    def test_malformed_optional_tags(self):
        track = self.inspect(fmt() + chunk(b'LIST', b'INFOINAM\xff\xff\xff\xff') + self.data
                             + chunk(b'ID3 ', b'ID3\x04\0\0\xff\0\0\0'))
        self.assertEqual(track.title, self.path.stem)

    def test_extended_format(self):
        track = self.inspect(extensible(code=3, bits=32) + self.data)
        self.assertEqual((track.floating, track.bits, track.seconds), (True, 32, 0.01))
        self.assertEqual(self.inspect(extensible() + chunk(b'data', bytes(6))).seconds, 1 / 48000)

    def test_invalid_audio(self):
        with self.assertRaises(OSError):
            inspect_track(self.path)
        for body in [b'', fmt(), self.data, fmt() + fmt() + self.data, fmt() + chunk(b'data', b'x'),
                     fmt(rate=123) + self.data, fmt(3) + self.data, fmt(code=3) + self.data,
                     extensible(bits=32, guid_end=0) + self.data, fmt() + b'data\xff\xff\xff\xff']:
            with self.subTest(body=body[:36]), self.assertRaises(ValueError):
                self.inspect(body)
        self.path.write_bytes(riff(fmt() + self.data)[:-1])
        with self.assertRaises(ValueError):
            inspect_track(self.path)


if __name__ == '__main__':
    unittest.main()
