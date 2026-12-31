"""Offline Main 10 frame protocol, preview conversion and prefetch tests."""
from io import BytesIO
from pathlib import Path
import random
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.video import AvcReader, CODECS, ENTRY, HEADER, Info, Presentation, yuv420p10_image


def words(*values):
    return struct.pack(f'<{len(values)}H', *values)


UNTAGGED = struct.pack('<II4BQQ4I', 0xfffffffc, 36, 0, 2, 2, 2, 1, 1, 0, 0, 0, 0)


class Main10Preview(unittest.TestCase):
    def test_headers(self):
        self.assertEqual(CODECS[7], 'H.265 Main 10')
        for magic, channels in ((b'RPV1', 0), (b'RPV1', 2), (b'RPV2', 2), (b'RPV3', 6)):
            info = Info.parse(HEADER.pack(magic, 174, 98, 7, 48000, channels, 24, 24, 24))
            self.assertEqual((info.channels, info.picture_bytes), (channels, 174*98*3))
            self.assertEqual((info.aac, info.ac3), (magic == b'RPV2', magic == b'RPV3'))
        for w, h, codec in ((3, 2, 7), (2, 3, 7), (2, 2, 8)):
            with self.assertRaises(ValueError):
                Info.parse(HEADER.pack(b'RPV1', w, h, codec, 48000, 0, 24, 24, 24))

    def test_luma_range_and_low_bits(self):
        raw = words(64, 940, 0, 1023, 512, 512)
        self.assertEqual(yuv420p10_image(raw, 2, 2).tobytes(), b'\0\0\0\xff\xff\xff'*2)
        # 65 and 66 become identical if converted to 8-bit with a right shift.
        raw = words(64, 65, 66, 67, 512, 512)
        self.assertEqual(yuv420p10_image(raw, 2, 2).tobytes(), bytes(6)+bytes([1])*6)

    def test_matrix_against_scalar_and_strip_boundaries(self):
        rng = random.Random(10)
        w, h = 18, 134
        data = [rng.randrange(1024) for _ in range(w*h*3//2)]
        raw = words(*data)
        image = yuv420p10_image(raw, w, h)
        self.assertEqual((image.size, image.mode), ((w, h), 'RGB'))
        for y in range(h):
            for x in range(w):
                chroma = w*h + (y//2)*(w//2) + x//2
                luma = (data[y*w+x]-64)/876
                u = (data[chroma]-512)/896
                v = (data[chroma+w*h//4]-512)/896
                red = luma + 2*(1-.299)*v
                blue = luma + 2*(1-.114)*u
                green = (luma-.299*red-.114*blue)/.587
                for actual, value in zip(image.getpixel((x, y)), (red, green, blue)):
                    self.assertLessEqual(abs(actual-min(255, max(0, value*255))), .5002)

    def test_invalid_word_and_length(self):
        for raw in (bytes(6), bytes(11), bytes(13), words(1024, 64, 64, 64, 512, 512),
                    words(64, 64, 64, 64, 65535, 512), words(64, 64, 64, 64, 512, 1024)):
            with self.assertRaises(ValueError):
                yuv420p10_image(raw, 2, 2)
        for w, h in ((3, 2), (2, 3), (2, 0), (0, 2)):
            with self.assertRaises(ValueError):
                yuv420p10_image(bytes(w*h*3), w, h)

    def test_reader_and_presentation(self):
        header = HEADER.pack(b'RPV1', 2, 2, 7, 48000, 0, 1, 24, 1)
        with tempfile.TemporaryFile() as stream:
            stream.write(b'compressed')
            stream.flush()
            video = Presentation(BytesIO(header+ENTRY.pack(0, 0, 10)), stream)
            value = words(64, 940, 0, 1023, 512, 512)
            proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(UNTAGGED+struct.pack('<II', 0, 12)+value))
            video.decoder = AvcReader(proc, video.info)
            self.addCleanup(video.decoder.close)
            self.assertEqual(video._decode(0, False).tobytes(), b'\0\0\0\xff\xff\xff'*2)
            self.assertEqual(proc.stdin.getvalue(), struct.pack('<II', 0xfffffffc, 0))
            for idx, size, body in ((0, 6, bytes(6)), (1, 12, value), (0, 12, value[:-1])):
                proc.stdout = BytesIO(struct.pack('<II', idx, size)+body)
                with self.assertRaises(ValueError):
                    video._decode(0, False)

    def test_prefetch_budget(self):
        for w, h, codec, count in ((4096, 2160, 7, 0), (3840, 2160, 7, 1), (1920, 1080, 7, 4),
                                   (3840, 2160, 6, 2), (4096, 2160, 5, 1)):
            proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(UNTAGGED))
            reader = AvcReader(proc, Info(w, h, codec, 48000, 0, 10, 1, 1))
            self.addCleanup(reader.close)
            self.assertEqual(reader.ahead, count)
            self.assertLessEqual(reader.info.picture_bytes*reader.ahead, 24*1024*1024)


if __name__ == '__main__':
    unittest.main()
