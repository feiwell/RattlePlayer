"""Run with python3 tests/decode_bench_test.py on Linux/WSL."""

import hashlib
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
import unittest


FAKE = r'''#!/usr/bin/env python3
import os, struct, sys, time

name = os.path.basename(sys.argv[0])
args = sys.argv[1:]
ff = name == 'ff'
movie = args[args.index('-i') + 1] if ff else args[1]
codec, count, fault = movie.split('.')
size = 12 if codec == '7' else 6
if args[0] == '--probe':
    sys.stdout.buffer.write(struct.pack('<4s6I2Q', b'RPV1', 2, 2, int(codec),
                                        48000, 0, int(count), 24, int(count)))
    sys.exit()
if ff:
    assert args[args.index('-pix_fmt')+1] == ('yuv420p10le' if size == 12 else 'yuv420p')
    assert '-an' in args and '-fps_mode' in args
    name += args[args.index('-threads')+1]
    count = args[args.index('-frames:v')+1]
else:
    assert args[0] == '--frames'
with open('runs', 'a') as log:
    print(name, file=log)
if fault == 'late':
    with open('runs') as log:
        if len(log.readlines()) > 1:
            fault = 'size'
for i in range(int(count)):
    if not ff:
        request = sys.stdin.buffer.read(4)
        if request == b'\xff'*4:
            break
        command, = struct.unpack('<I', request)
        if command != i:
            assert name == 'core' and fault == 'ahead' and command == (i | 1 << 30)
            with open('flags', 'a') as log:
                print(i, file=log)
        if fault == 'hang':
            time.sleep(60)
        head = struct.pack('<II', command + (fault == 'index'), size + (fault == 'size'))
        os.write(1, head[:3])
        if fault == 'header':
            sys.exit()
        os.write(1, head[3:])
    data = bytes([i + (name == fault)]) * size
    os.write(1, data[:2])
    if fault == 'short' or (ff and fault == 'ffshort'):
        sys.exit()
    os.write(1, data[2:])
else:
    if not ff:
        assert sys.stdin.buffer.read(4) == b'\xff'*4
if fault == 'extra':
    os.write(1, b'x')
if fault == 'exit':
    sys.exit(7)
'''


class CommandTest(unittest.TestCase):
    def test_core_cannot_be_overridden(self):
        for script in ('decode_bench.py', 'audio_bench.py'):
            for extra in (['--core', 'other'], ['--core=other'], ['--cor', 'other']):
                with self.subTest(script=script, extra=extra):
                    cmd = [sys.executable, '-B', str(Path(__file__).with_name(script)),
                           '--core', 'tested', *extra]
                    if script == 'decode_bench.py':
                        cmd.append('sample.mp4')
                    run = subprocess.run(cmd, capture_output=True, timeout=10)
                    self.assertEqual(run.returncode, 2, run.stderr)
                    self.assertIn(b'--cor', run.stderr)


@unittest.skipUnless(sys.platform.startswith('linux'), 'WSL/Linux subprocess and timer tests')
class BenchTest(unittest.TestCase):
    def setUp(self):
        script = Path(__file__).resolve().with_name('decode_bench.py')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name)
        for name in ('core', 'old', 'ff'):
            exe = self.cwd / name
            exe.write_text(FAKE)
            exe.chmod(0o755)
        self.cmd = [sys.executable, str(script), '--core', './core', '--rounds', '2']

    def run_cli(self, *args):
        return subprocess.run(self.cmd + list(args), cwd=self.cwd, text=True,
                              capture_output=True, timeout=20)

    def test_variable_length_and_order(self):
        result = self.run_cli('--baseline', './old', '--ffmpeg', './ff', '--frames', '3',
                              '5.2.ok', '6.5.ok', '7.1.ok')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 12)
        for line in result.stdout.splitlines():
            value, rounds = line.split('median_fps=')[1].split(' rounds_fps=[')
            rates = list(map(float, rounds.rstrip(']').split(',')))
            self.assertEqual(len(rates), 2)
            self.assertAlmostEqual(float(value), median(rates), delta=0.0011)
        for n, size in [(2, 6), (3, 6), (1, 12)]:
            digest = hashlib.sha256(b''.join(bytes([i])*size for i in range(n))).hexdigest()
            self.assertEqual(result.stdout.count(digest), 4)
            self.assertIn(f'frames={n}', result.stdout)
        order = ['core', 'old', 'ff1', 'ff0']
        self.assertEqual((self.cwd / 'runs').read_text().splitlines(),
                         (order + order + order[1:] + order[:1] + order[2:] + order[:2]) * 3)

    def test_only_current_core_receives_look_ahead(self):
        result = self.run_cli('--baseline', './old', '--ffmpeg', './ff', '--look-ahead',
                              '--metrics', '7.3.ahead')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('method=core-ahead frames=3', result.stdout)
        self.assertEqual(len(result.stdout.splitlines()), 5)
        self.assertEqual(result.stdout.count('first_ms='), 5)
        self.assertEqual(result.stdout.count('cpu_ms='), 5)
        self.assertEqual((self.cwd / 'flags').read_text().splitlines(), ['0', '1', '2'] * 4)

    def test_disagreement_before_timing(self):
        for fault in ('old', 'ff0'):
            result = self.run_cli('--baseline', './old', '--ffmpeg', './ff', '5.1.' + fault)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('SHA-256', result.stderr)
            self.assertNotIn('fps=', result.stdout)
        self.assertEqual((self.cwd / 'runs').read_text().splitlines().count('core'), 2)

    def test_errors(self):
        for fault in ('header', 'index', 'size', 'short', 'extra', 'exit', 'ffshort', 'hang'):
            with self.subTest(fault=fault):
                result = self.run_cli('--timeout', '1', '--ffmpeg', './ff', '5.1.' + fault)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('Traceback', result.stderr)
                self.assertIn(fault, result.stderr)
                if fault == 'hang':
                    self.assertIn('timeout', result.stderr)

    def test_timed_round_still_checks_header(self):
        result = self.run_cli('7.2.late')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('core round 1 frame 0', result.stderr)
        self.assertEqual(result.stdout, '')


if __name__ == '__main__':
    unittest.main()
