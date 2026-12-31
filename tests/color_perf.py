"""Compare synthetic RGB conversions with a trusted baseline desktop directory."""
import argparse
import importlib.util
from pathlib import Path
import statistics
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop import color, video


def load(folder, name):
    spec = importlib.util.spec_from_file_location('desktop._baseline_'+name, folder/(name+'.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def cases(w, h, depth):
    raw = np.random.default_rng(273).integers(1 << depth, size=w*h*3//2,
                                              dtype='u1' if depth == 8 else '<u2').tobytes()
    if depth == 8:
        yield 'legacy', (raw, w, h)
    for label, tags in [('SDR', (0, 1, 1, 1)), ('PQ', (0, 9, 16, 9)), ('HLG', (0, 9, 18, 9))]:
        yield label, (raw, w, h, depth, color.Color(*tags))


def bench(rounds, baseline):
    old, legacy = load(baseline, 'color'), load(baseline, 'video')
    for w, h in [(1920, 1080), (3840, 2160)]:
        for depth in (8, 10):
            for label, args in cases(w, h, depth):
                pair = (legacy.yuv420_image, video.yuv420_image) if label == 'legacy' else (old.image, color.image)
                if pair[0](*args).tobytes() != pair[1](*args).tobytes():
                    raise AssertionError((w, h, depth, label))
                times = [[], []]
                for i in range(rounds):
                    for j in (i%2, 1-i%2):
                        start = time.perf_counter()
                        frame = pair[j](*args)
                        times[j].append(1000*(time.perf_counter()-start))
                        del frame
                a, b = map(statistics.median, times)
                print(h, depth, label, f'{a:.2f} {b:.2f} {a/b:.2f}x', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, required=True, help='desktop folder from the older checkout')
    parser.add_argument('--rounds', type=int, default=7)
    options = parser.parse_args()
    if options.rounds < 1 or not all((options.baseline/f).is_file() for f in ('color.py','video.py')):
        parser.error('expected positive --rounds and a desktop folder with color.py and video.py')
    bench(options.rounds, options.baseline)
