"""PCM validation tests for audio_bench.py; no decoder or media files required."""
from contextlib import contextmanager, redirect_stdout
import hashlib
from io import BytesIO, StringIO
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import audio_bench as bench


class MP3BenchTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(__file__)
        self.pcm = struct.pack('<4h', -32768, 32767, -1, 7)
        self.outputs = {}
        self.late = {}
        self.calls = []

    @contextmanager
    def process(self, argv, timeout):
        self.assertEqual(timeout, 120)
        name = argv[0]
        if argv[1] == '--control':
            name = 'probe'
            data = struct.pack('<IIIHBB', 0, len(self.pcm)//4, 48000, 0, 100, 0)
        else:
            data = self.pcm
            if name == 'ffmpeg':
                self.assertEqual(argv[argv.index('-i')+1], self.path)
                self.assertNotIn('-ar', argv)
                self.assertNotIn('-ac', argv)
                self.assertNotIn('-af', argv)
                name += argv[argv.index('-threads:a')+1]
        if self.calls.count(name) >= 3 and name in self.late:
            self.outputs[name] = self.late[name]
        self.calls.append(name)
        yield SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(self.outputs.get(name, data)))

    def measure(self):
        output = StringIO()
        with patch.object(bench, 'process', self.process), redirect_stdout(output):
            bench.measure_track(self.path, 'core', 'old', 'ffmpeg', 2)
        return output.getvalue()

    def test_peak_across_buffers_and_order(self):
        self.pcm *= 32769  # cross the 256 KiB read boundary
        self.outputs['ffmpeg1'] = self.pcm[:-2] + struct.pack('<h', -1)
        self.outputs['ffmpeg0'] = struct.pack('<h', -32767) + self.pcm[2:]
        with patch.object(bench, 'read_pcm', wraps=bench.read_pcm) as read:
            summary = self.measure()
        order = ['core', 'old', 'ffmpeg1', 'ffmpeg0']
        self.assertEqual(self.calls, ['probe'] + order + order + order[1:] + order[:1] + order)
        self.assertIn(hashlib.sha256(self.pcm).hexdigest(), summary)
        self.assertIn('ffmpeg-one peak=8 LSB, ffmpeg-auto peak=1 LSB', summary)
        for call in read.call_args_list[4:-4]:
            self.assertEqual(len(call.args), 2)
            self.assertFalse(call.kwargs)  # no hashes or sample comparison in timed runs

    def test_late_same_length_change_prevents_reporting(self):
        for name in ('core', 'old', 'ffmpeg1', 'ffmpeg0'):
            with self.subTest(name=name):
                self.calls.clear()
                self.outputs.clear()
                self.late = {name: bytes(len(self.pcm))}
                with self.assertRaisesRegex(ValueError, 'SHA-256'):
                    self.measure()

    def test_resampled_audio_requires_same_baseline_and_stable_reference(self):
        source = struct.pack('<IIIHBB', 0, 147, 44100, 0, 100, 0)
        self.pcm = bytes(160*4)
        different = struct.pack('<hh', -42, 17) * 160
        seen = []

        @contextmanager
        def resampled(argv, timeout):
            block = self.pcm
            if argv[1] == '--control':
                block = source
            if argv[0] == 'ffmpeg':
                self.assertNotIn('-ac', argv)
                self.assertEqual(argv[argv.index('-ar')+1], '48000')
                seen.append('-af' in argv)
                block = different
            yield SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(self.outputs.get(argv[0], block)))

        output = StringIO()
        with patch.object(bench, 'process', resampled), redirect_stdout(output):
            bench.measure_track(self.path, 'core', 'old', 'ffmpeg', 1, resample=True)
            self.assertEqual(seen, [False, True]*3)
            self.assertIn('ffmpeg-64 peak=42 LSB', output.getvalue())
            self.outputs['old'] = different
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                bench.measure_track(self.path, 'core', 'old', 'ffmpeg', 1, resample=True)
            self.outputs.clear()
            self.outputs['ffmpeg'] = different[:-4]
            with self.assertRaisesRegex(ValueError, 'expected 640'):
                bench.measure_track(self.path, 'core', 'old', 'ffmpeg', 1, resample=True)

    def test_independent_latency_and_cpu_metrics(self):
        self.pcm *= 2000
        measurements = []
        with patch.object(bench, 'process', self.process), \
                patch.object(bench, 'child_cpu', side_effect=[1.0, 1.125]), \
                patch.object(bench.time, 'perf_counter', side_effect=[10.0, 10.25, 12.0]):
            elapsed = bench.read_pcm(['core', '--file'], len(self.pcm), timings=measurements)
        self.assertEqual(elapsed, 2.0)
        self.assertEqual(measurements, [(.25, .125)])
        self.assertIn('first_ms=250.000 cpu_ms=125.000', bench.metrics_text(measurements))
        self.assertEqual(bench.metrics_text([]), '')

    def test_bad_output_prevents_timing(self):
        for name, data, message in (
            ('probe', b'', 'short control packet'),
            ('probe', struct.pack('<IIIHBB', 0, 2, 44100, 0, 100, 0), '48000 Hz'),
            ('core', self.pcm[:-4], 'bytes'),
            ('old', self.pcm[:-2] + struct.pack('<h', 6), 'SHA-256'),
            ('ffmpeg1', self.pcm[4:] + self.pcm[:4], 'peak 32767'),
            ('ffmpeg0', self.pcm[:-2] + struct.pack('<h', -2), 'peak 9'),
            ('ffmpeg0', self.pcm[:-4], 'bytes'),
            ('ffmpeg1', self.pcm + bytes(4), 'extra PCM'),
        ):
            with self.subTest(name=name, message=message), patch.object(bench, 'time_jobs') as timing:
                self.outputs = {name: data}
                with self.assertRaisesRegex(ValueError, message):
                    self.measure()
                timing.assert_not_called()

    def test_mp3_requires_both_references(self):
        for option in ('--baseline', '--ffmpeg'):
            args = ['bench', '--core', 'core', option, 'other', '--mp3', 'input.mp3']
            with patch.object(sys, 'argv', args), patch.object(sys, 'stderr', StringIO()):
                with self.assertRaises(SystemExit) as failure:
                    bench.main()
                self.assertEqual(failure.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
