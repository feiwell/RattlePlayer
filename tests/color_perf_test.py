"""Concurrent conversion must preserve the same pixels across strip boundaries."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.color import Color, image
from desktop.video import yuv420_image


class ParallelColor(unittest.TestCase):
    def test_mixed_frames(self):
        w, h, repeats = 1018, 22, 25
        rng = np.random.default_rng(420)
        jobs = []
        for depth, tags in ((8, None), (8, Color(1, 1, 1, 1)), (10, Color()),
                            (10, Color(1, 9, 16, 9)), (8, Color(0, 1, 18, 1))):
            planes = [rng.integers(1 << depth, size=n, dtype='u1' if depth == 8 else '<u2').tobytes()
                      for n in (w*h, w*h//4, w*h//4)]
            convert = yuv420_image if tags is None else image
            extra = () if tags is None else (depth, tags)
            expected = convert(b''.join(planes), w, h, *extra).tobytes()*repeats
            raw = b''.join(p*repeats for p in planes)
            jobs.append((convert, (raw, w, h*repeats, *extra), expected))
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = [(pool.submit(fn, *args), expected) for fn, args, expected in jobs]
            for future, expected in results:
                result = future.result()
                self.assertEqual((result.mode, result.size), ('RGB', (w, h*repeats)))
                self.assertTrue(result.tobytes() == expected)
