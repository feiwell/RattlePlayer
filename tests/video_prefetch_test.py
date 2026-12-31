"""Offline checks for raw frame reuse and the single RGB lookahead slot."""
from io import BytesIO
from pathlib import Path
import struct
import sys
from threading import Event, get_ident
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop import video


class Pipe:
    def __init__(self):
        self.calls = []
        self.workers = set()

    def write(self, data):
        self.calls.append(struct.unpack('<I', data)[0])

    def flush(self):
        pass

    def read(self, size):
        i = self.calls[-1]
        if i == 0xfffffffc:
            return (struct.pack('<II', i, 36) if size == 8 else
                    struct.pack('<4BQQ4I', 0, 2, 2, 2, 1, 1, 1, 0, 0, 0))
        self.workers.add(get_ident())
        if size == 8:
            return struct.pack('<II', i, 6)
        return bytes([16, 16+20*i, 16, 16, 128, 128])


class IntoPipe(Pipe):
    """Fragment each raw frame and retain references to check buffer identity."""
    def __init__(self):
        super().__init__()
        self.buffers = []

    def readinto(self, data):
        offset = 6-len(data)
        if not offset:
            self.buffers.append(data.obj)
        data[:2] = super().read(6)[offset:offset+2]
        return 2


class PreviewTest(unittest.TestCase):
    def reader(self, width=2, height=2, count=7, pipe=None):
        self.pipe = pipe or Pipe()
        info = video.Info(width, height, 5, 48000, 0, count, 25, count)
        reader = video.AvcReader(SimpleNamespace(stdin=self.pipe, stdout=self.pipe), info)
        self.addCleanup(reader.close)
        return reader

    def test_readinto_truncation_and_bad_header_never_return_old_bytes(self):
        header = struct.pack('<II', 0, 6)
        for reply in (header[:7], struct.pack('<II', 1, 6), struct.pack('<II', 0, 7),
                      header, header+b'abcde'):
            with self.subTest(reply=reply):
                proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(reply))
                with self.assertRaises(ValueError):
                    video._read_payload(proc, 0, 6, bytearray(b'abcdef'))

    def test_raw_ring_with_and_without_lookahead(self):
        # Exercise the UHD queue depths with tiny pictures.
        for ahead in (0, 1, 2):
            with self.subTest(ahead=ahead):
                reader = self.reader(pipe=IntoPipe())
                reader.ahead = ahead
                with patch.object(reader, 'converter', None):
                    images = [reader.picture(i, True) for i in range(7)]
                self.assertEqual([img.getpixel((0, 0))[0] for img in images],
                                 [round(20*i*255/219) for i in range(7)])
                self.assertEqual(len(self.pipe.buffers), 7)
                self.assertEqual(len(set(map(id, self.pipe.buffers))), 1+ahead)
                self.assertIsNone(reader.spare)
                self.assertFalse(reader.pending)

    def test_preview_releases_only_after_consumption(self):
        reader = self.reader(pipe=IntoPipe())
        reader.picture(0, True)
        reader.preview.result(timeout=5)
        first = reader.pending[1].result(timeout=5)
        self.assertIsInstance(first, bytearray)
        self.assertIsNot(reader.spare, first)
        reader.picture(1, True)
        self.assertIs(reader.pending[5].result(timeout=5), first)
        self.assertIsNone(reader.spare)
        self.assertEqual(reader.picture(2, True).getpixel((0, 0)), (47,)*3)
        self.assertEqual(reader.picture(3, True).getpixel((0, 0)), (70,)*3)
        self.assertIsNotNone(reader.spare)
        reader.picture(4, False)
        self.assertIsNone(reader.spare)
        reader.picture(0, True)
        self.assertIsNotNone(reader.spare)
        reader.close()
        self.assertIsNone(reader.spare)

    def test_resume_one_slot_and_last_frame(self):
        reader = self.reader()
        self.assertEqual(reader.picture(0, False).size, (1, 2))
        self.assertFalse(reader.pending)
        self.assertIsNone(reader.preview)
        reader.prefetch(0)
        first = reader.preview
        first.result(timeout=5)
        reader.pending[4].result(timeout=5)
        reader.prefetch(0)
        self.assertIs(reader.preview, first)
        self.assertEqual(list(reader.pending), [1, 2, 3, 4])
        for i in range(1, 7):
            self.assertEqual(reader.picture(i, True).getpixel((0, 0)), (round(20*i*255/219),)*3)
        self.assertIsNone(reader.preview)
        self.assertFalse(reader.pending)
        self.assertEqual(self.pipe.calls, [0xfffffffc, *range(7)])
        self.assertEqual(len(self.pipe.workers), 1)

    def test_skip_inflight_conversion_then_paused_seek(self):
        reader = self.reader()
        started, release = Event(), Event()
        self.addCleanup(release.set)
        convert = reader._convert

        def delayed(raw):
            if raw[1] == 36:
                started.set()
                if not release.wait(5):
                    raise TimeoutError('stale preview')
            return convert(raw)

        with patch.object(reader, '_convert', delayed):
            reader.picture(0, True)
            self.assertTrue(started.wait(5))
            stale = reader.preview
            self.assertEqual(reader.picture(2, True).getpixel((0, 0)), (47,)*3)
            self.assertIs(reader.preview, stale)
            self.assertLessEqual(len(reader.pending)+1, reader.ahead)
            self.assertEqual(reader.picture(0, False).getpixel((0, 0)), (0,)*3)
            self.assertFalse(reader.pending)
            release.set()
            self.assertIsNone(stale.result(timeout=5))
        self.assertEqual(reader.picture(1, False).getpixel((0, 0)), (23,)*3)
        self.assertIsNone(reader.preview)

    def test_error_only_when_requested_and_stop(self):
        reader = self.reader(pipe=IntoPipe())
        reader.picture(0, False)
        with patch.object(reader, '_convert', side_effect=ValueError('bad preview')):
            reader.prefetch(0)
            with self.assertRaisesRegex(ValueError, 'bad preview'):
                reader.picture(1, True)
        self.assertIsNone(reader.spare)
        reader.picture(2, True)
        reader.close()
        self.assertFalse(reader.pending)
        self.assertIsNone(reader.preview)
        self.assertIsNone(reader.source)

    def test_backtrack_while_skipped_preview_still_holds_raw(self):
        for jump in (6, 3):
            with self.subTest(jump=jump):
                self.check_backtrack(jump)

    def check_backtrack(self, jump):
        reader = self.reader(count=12, pipe=IntoPipe())
        started, release = Event(), Event()
        self.addCleanup(release.set)
        convert = reader._convert

        def delayed(raw):
            if raw[1] == 16 + 20*5 and not started.is_set():
                started.set()
                if not release.wait(5):
                    raise TimeoutError('stale preview')
            return convert(raw)

        with patch.object(reader, '_convert', delayed):
            reader.picture(4, True)
            self.assertTrue(started.wait(5))
            stale = reader.preview
            raw = reader.pending[5].result(timeout=5)
            reader.picture(jump, True)
            reader.pending[jump+3].result(timeout=5)
            # Jumping past 5 discards its request. Jumping back retains the
            # same raw data in the queue while its first conversion is busy.
            self.assertEqual(reader.picture(5, True).getpixel((0, 0)), (116,)*3)
            self.assertEqual(self.pipe.calls.count(5), 2 if jump == 6 else 1)
            self.assertIsNot(reader.spare, raw)
            self.assertFalse(stale.done())
            self.assertLessEqual(len(reader.pending)+1, reader.ahead)
            self.assertEqual(set(reader.pending), {6, 7, 8})
            reader.picture(6, True)
            reader.pending[9].result(timeout=5)
            self.assertEqual(raw[1], 116)
            release.set()
            self.assertIsNone(stale.result(timeout=5))
        reader.prefetch(6)
        self.assertEqual(set(reader.pending), {7, 8, 9, 10})

    def test_pillow_storage_cap(self):
        self.assertIsNotNone(self.reader(1920, 1080).converter)
        self.assertIsNone(self.reader(2048, 1026).converter)


class PlaybackBenchmarkTest(unittest.TestCase):
    def test_mkv_crop_size_is_stable_and_bounded(self):
        import video_bench
        info = video.Info(480, 270, 7, 48000, 2, 2, 25, 2)

        def measure(name, first, last):
            with patch.object(video_bench, 'probe', return_value=info), \
                    patch.object(video_bench, 'Transport') as transport, patch('builtins.print'):
                transport.return_value.snapshot.side_effect = [
                    SimpleNamespace(state=state, muted=True, volume=0, pcm=b'',
                                    image=SimpleNamespace(size=size), video_index=index,
                                    position=index*info.frames)
                    for index, (state, size) in enumerate([('paused', first), ('ended', last)])]
                video_bench.measure(Path(name), False)

        crop = (469, 253)
        measure('sample.MKV', crop, crop)
        for name, first, last in (('sample.mkv', crop, (480, 270)),
                                  ('sample.mkv', (481, 253), (481, 253)),
                                  ('sample.mp4', crop, crop)):
            with self.subTest(name=name, first=first, last=last):
                with self.assertRaisesRegex(RuntimeError, 'picture'):
                    measure(name, first, last)


if __name__ == '__main__':
    unittest.main()
