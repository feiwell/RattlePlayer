"""Scalar color references independent of the desktop's strip and lookup code."""
import math
from pathlib import Path
import random
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.color import Color, image


def signal(y, u, v, depth, color):
    step = 1 << (depth-8)
    peak = (1 << depth)-1
    y = y/peak if color.full else (y/step-16)/219
    u = (u-128*step)/(peak if color.full else 224*step)
    v = (v-128*step)/(peak if color.full else 224*step)
    kr, kb = {1: (.2126, .0722), 9: (.2627, .0593)}.get(color.matrix, (.299, .114))
    r = y + 2*(1-kr)*v
    b = y + 2*(1-kb)*u
    g = (y - kr*r - kb*b)/(1-kr-kb)
    return tuple(min(1, max(0, x)) for x in (r, g, b))


def pq(x):
    p = x**(1/78.84375)
    return 10000 * (max(0, p-.8359375) / (18.8515625-18.6875*p))**(1/.1593017578125)


def hlg(x):
    if x <= .5:
        return x*x/3
    return (math.exp((x-.55991073)/.17883277)+.28466892)/12


def srgb(x):
    return 12.92*x if x <= .0031308 else 1.055*x**(1/2.4)-.055


def to_709(r, g, b):
    return (1.660491*r-.587641*g-.072850*b, -.124550*r+1.132900*g-.008350*b,
            -.018151*r-.100579*g+1.118730*b)


def reference(y, u, v, depth, color):
    rgb = signal(y, u, v, depth, color)
    wide = color.primaries == 9
    if color.transfer in (16, 18):
        linear = tuple(map(pq if color.transfer == 16 else hlg, rgb))
        weights = (.2627, .6780, .0593) if wide else (.2126, .7152, .0722)
        luminance = sum(w*c for w, c in zip(weights, linear))
        if color.transfer == 18:
            gain = 1000*luminance**.2
            linear = tuple(c*gain for c in linear)
            luminance *= gain
        if wide:
            linear = to_709(*linear)
        rgb = [srgb(x/(luminance+80)) for x in linear]
    elif wide:
        rgb = [max(0, c)**(1/2.4) for c in to_709(*(x**2.4 for x in rgb))]
    return tuple(round(255*min(1, max(0, x))) for x in rgb)


class ColorMath(unittest.TestCase):
    def compare(self, color, depth):
        w, h = 10, 70
        rng = random.Random(273)
        values = [rng.randrange(1 << depth) for _ in range(w*h*3//2)]
        raw = struct.pack(f'<{len(values)}' + ('B' if depth == 8 else 'H'), *values)
        result = image(raw, w, h, depth, color)
        self.assertEqual((result.size, result.mode), ((w, h), 'RGB'))
        for y in range(h):
            for x in range(w):
                pos = w*h + y//2 * (w//2) + x//2
                pixel = values[y*w+x], values[pos], values[pos+w*h//4]
                expected = reference(*pixel, depth, color)
                actual = result.getpixel((x, y))
                self.assertLessEqual(max(abs(a-b) for a, b in zip(expected, actual)), 1,
                                     (color, depth, pixel, actual, expected))

    def test_sdr_matrices_and_ranges(self):
        for depth in (8, 10):
            for full in (0, 1):
                for matrix in (1, 5, 6, 9):
                    self.compare(Color(full, 2, 2, matrix), depth)
                self.compare(Color(full, 9, 14, 9), depth)

    def test_hdr_with_and_without_gamut_conversion(self):
        for transfer in (16, 18):
            for depth in (8, 10):
                for full in (0, 1):
                    for primaries in (9, 1):
                        self.compare(Color(full, primaries, transfer, primaries), depth)

    def test_hdr_neutral_ramps(self):
        raw = struct.pack('<3072H', *range(1024), *range(1024), *([512]*1024))
        for transfer in (16, 18):
            color = Color(0, 9, transfer, 9)
            rendered = image(raw, 1024, 2, 10, color)
            ramp = [rendered.getpixel((x, 0)) for x in range(1024)]
            self.assertTrue(all(r == g == b for r, g, b in ramp))
            self.assertEqual(sorted(ramp), ramp)
            self.assertEqual(ramp[64], (0, 0, 0))
            self.assertLess(ramp[721], ramp[940])
            self.assertEqual(ramp[940], (254,)*3 if transfer == 16 else (247,)*3)
            self.assertEqual(ramp[940], ramp[-1])

    def test_unspecified_and_unknown(self):
        raw = bytes((0, 16, 128, 255, 95, 140))
        render = lambda color: image(raw, 2, 2, 8, color).tobytes()
        self.assertEqual(render(Color()), render(Color(0, 255, 255, 255)))
        self.assertEqual(render(Color()), render(Color(matrix=6)))
        self.assertNotEqual(render(Color()), render(Color(full=1)))
        self.assertEqual(render(Color(0, 2, 16, 9)), render(Color(0, 9, 16, 9)))

    def test_parallel_strips_match_small_image(self):
        # Odd number of chroma rows in each repeated pattern. No overlap
        # or skipped samples at the thread and strip boundaries.
        w, h, repeats = 1024, 18, 31
        y = random.Random(273).randbytes(w*h)
        u = random.Random(274).randbytes(w*h//4)
        v = random.Random(275).randbytes(w*h//4)
        for transfer in (14, 16, 18):
            color = Color(0, 9, transfer, 9)
            expected = image(y+u+v, w, h, 8, color).tobytes() * repeats
            actual = image(y*repeats+u*repeats+v*repeats, w, h*repeats, 8, color)
            self.assertEqual(actual.tobytes(), expected)

    def test_invalid_inputs(self):
        for args in ((2,), (-1,), (0, 256), (0, 0, -1), (0, 2, 2, 300)):
            with self.assertRaises(ValueError):
                Color(*args)
        for depth, raw in ((8, bytes(5)), (9, bytes(12)), (10, bytes(11)),
                           (10, bytes(10)+b'\x00\x04')):
            with self.assertRaises(ValueError):
                image(raw, 2, 2, depth)


if __name__ == '__main__':
    unittest.main()
