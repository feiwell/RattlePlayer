"""Self-contained FLAC metadata fixtures, with no codec, WSL or device access."""
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.app import scan
from desktop.media import cover_image, inspect_track
from desktop.session import Mark, Session
from scripts.playlist import Playlist


def info(rate=44100, channels=2, bits=24, samples=88200, low=16, high=4096):
    v = (rate << 44) | ((channels-1) << 41) | ((bits-1) << 36) | samples
    return struct.pack('>HH6xQ16x', low, high, v)


def flac(*blocks, audio=b'\xff\xf8'):
    # Only a frame marker is needed; audio data is never decoded by the scanner.
    data = bytearray(b'fLaC')
    for i, (kind, payload) in enumerate(blocks):
        data.append(kind | (0x80 if i+1 == len(blocks) else 0))
        data.extend(len(payload).to_bytes(3, 'big'))
        data.extend(payload)
    return data + audio


def comments(*items):
    def field(data):
        return struct.pack('<I', len(data)) + data
    return field(b'test') + struct.pack('<I', len(items)) + b''.join(field(i) for i in items)


def png(rgb):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    ihdr = struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) +
            chunk(b'IDAT', zlib.compress(b'\0' + bytes(rgb))) + chunk(b'IEND', b''))


def picture(kind, data, mime=b'image/png'):
    desc = '封面'.encode()
    return (struct.pack('>II', kind, len(mime)) + mime + struct.pack('>I', len(desc)) + desc
            + struct.pack('>IIIII', 1, 1, 24, 0, len(data)) + data)


class FlacDesktopTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / '本地 样本.FLAC'

    def inspect(self, data):
        self.path.write_bytes(data)
        return inspect_track(self.path)

    def test_streaminfo_and_comments(self):
        tags = comments(b'bad', b'TITLE=\xff', 'Title=试听=甲'.encode(), b'title=ignored',
                        b'ARTIST=Test\nArtist', b'album=Test Album')
        t = self.inspect(flac((0, info()), (1, bytes(37)), (4, tags), (2, b'X123')))
        self.assertEqual((t.container, t.seconds, t.rate, t.bits, t.channels, t.floating),
                         ('FLAC', 2, 44100, 24, 2, False))
        self.assertEqual((t.title, t.artist, t.album), ('试听=甲', 'Test Artist', 'Test Album'))
        for bits in (4, 8, 12, 16, 20, 24, 32):
            t = self.inspect(flac((0, info(96000, 1, bits, 0xffffffff, high=65535))))
            self.assertEqual((t.bits, t.channels, t.title), (bits, 1, self.path.stem))
            self.assertEqual(round(t.rate * t.seconds), 0xffffffff)

    def test_bad_headers(self):
        invalid = [b'OggS', b'fLaC', flac((0, info()), audio=b''), flac((0, info()[:-1])),
                   flac((0, info()), (0, info())), flac((127, b'')), flac((0, info()), (127, b'')),
                   flac((1, b''), (0, info())), flac((0, info()), (4, b'abc'))[:-3],
                   flac((0, info()), *[(1, b'')] * 4096)]
        invalid.extend(flac((0, info(**opts))) for opts in [dict(rate=123), dict(channels=3),
                       dict(bits=3), dict(samples=0), dict(samples=1<<32), dict(low=15), dict(high=15)])
        for i, data in enumerate(invalid):
            with self.subTest(i=i), self.assertRaises(ValueError):
                self.inspect(data)
        with patch('desktop.media._FLAC_METADATA', 42):
            self.inspect(flac((0, info())))
            with self.assertRaises(ValueError):
                self.inspect(flac((0, info()), (1, b'')))

    def test_optional_metadata_limits(self):
        for tags in [b'\xff'*8, b'\0'*4 + b'\xff'*8, comments(b'TITLE=' + b'x'*5000),
                     comments(*([b'other=abc']*512), b'TITLE=too late')]:
            track = self.inspect(flac((0, info()), (4, tags), (6, b'\xff'*40)))
            self.assertEqual(track.title, self.path.stem)
            self.assertIsNone(cover_image(track))

    def test_lazy_art_front_priority_and_fallback(self):
        red, blue = png((255, 0, 0)), png((0, 0, 255))
        self.path.with_name('cover.png').write_bytes(red)
        with patch('desktop.media.Image.open', side_effect=AssertionError('unexpected artwork decoding')):
            track = self.inspect(flac((0, info()), (6, picture(4, red)), (6, picture(3, blue))))
        self.assertEqual(cover_image(track).getpixel((0, 0)), (0, 0, 255))
        for bad in [picture(3, blue, b'-->'), picture(3, blue)[:-1], picture(3, b'broken')]:
            track = self.inspect(flac((0, info()), (6, bad)))
            self.assertEqual(cover_image(track).getpixel((0, 0)), (255, 0, 0))

    def test_mixed_queue_and_session(self):
        self.inspect(flac((0, info())))
        wav = self.path.with_suffix('.wav')
        with wave.open(str(wav), 'wb') as out:
            out.setparams((1, 2, 48000, 4, 'NONE', 'NONE'))
            out.writeframes(bytes(8))
        tracks, errors = scan([wav, self.path, 'unsupported.mp3'])
        self.assertEqual(len(errors), 1)
        self.assertEqual([t.container for t in tracks], ['WAV', 'FLAC'])
        q = Playlist(tracks)
        q.index = 1
        session = Session()
        session.capture(q, 44100)
        session.remember(Mark.at(q.path, 44100))
        file = self.path.with_suffix('.json')
        session.save(file)
        restored = Session.read(file)
        queue, frame, skipped = restored.restore()
        self.assertEqual((queue.path, frame, skipped), (tracks[1], 44100, 0))
        self.assertEqual(restored.history[0].resume(queue.path), 44100)


if __name__ == '__main__':
    unittest.main()
