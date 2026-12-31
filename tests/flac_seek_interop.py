"""Seek/resume oracle: compare controlled FLAC pulls with whole-track WAV output.

Run in WSL against the built Rattle executable. No speaker or user media needed.
"""
import ctypes
import math
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile

from check import RATES, chunk, fmt, riff, status
from flac_interop import encode


def check_track(binary, lib, folder, rate, channels, bits):
    frames = 3 * rate + 17
    rng = random.Random(rate * 10 + channels)
    samples = [rng.randrange(-(1 << (bits - 1)), 1 << (bits - 1))
               for _ in range(frames * channels)]
    raw = b''.join(x.to_bytes(bits // 8, 'little', signed=True) for x in samples)
    wav = riff(fmt(channels, rate, bits) + chunk(b'data', raw))
    pcm = subprocess.run([binary], input=wav, check=True, capture_output=True, timeout=15).stdout
    if len(pcm) != 4 * math.ceil(frames * 48000 / rate):
        raise AssertionError('Unexpected sequential output duration')
    path = folder / '跳转 test.flac'
    encode(lib, path, samples, rate, channels, bits, 5)
    quantum = rate // math.gcd(rate, 48000)
    block = 960 * rate // 48000 // quantum * quantum
    # Include file edges, exact and off-phase jumps, reverse reads, the cached
    # one-second seek index and a final partial block. Avoid EOF until the end.
    targets = [2 * rate + 13, 1, rate, 4095, 4096, 4097, 0, 2 * rate,
               *[rng.randrange(frames - block - 1) for _ in range(8)], frames - 1]
    commands = bytearray()
    expected = bytearray(status(0, frames, rate))
    offsets = []
    previous_end = 0
    for target in targets:
        pos = target // quantum * quantum
        end = min(frames, pos + block)
        offsets.append((len(expected), target))
        commands.extend(b' j' + struct.pack('<I', target) + b'. .')
        expected.extend(status(previous_end, frames, rate, flags=1))
        expected.extend(status(pos, frames, rate, flags=1) * 2)
        expected.extend(status(pos, frames, rate))
        begin_byte = 4 * (pos * 48000 // rate)
        end_byte = 4 * ((end * 48000 + rate - 1) // rate)
        expected.extend(status(end, frames, rate, pcm[begin_byte:end_byte]))
        previous_end = end
    run = subprocess.run([binary, '--control', str(path)], input=commands,
                         capture_output=True, timeout=20)
    if run.returncode or run.stdout != expected:
        mismatch = next((i for i, (x, y) in enumerate(zip(run.stdout, expected)) if x != y),
                        min(len(run.stdout), len(expected)))
        jump = next((target for offset, target in reversed(offsets) if offset <= mismatch), None)
        raise AssertionError(f'{rate} Hz {channels}ch {bits}bit: exit {run.returncode}, '
                             f'first difference at byte {mismatch}, seek {jump}: {run.stderr!r}')
    return len(targets)


def check_dense_table(binary, folder):
    # A broken first frame means successful random reads must actually use
    # the table. The sample value identifies the selected frame unambiguously.
    from flac_vectors import _frame, _prefix, _subframe
    size, count = 1024, 1025
    data = bytearray()
    table = bytearray()
    for index in range(count):
        table.extend(struct.pack('>QQH', index * size, len(data), size))
        data.extend(_frame(index, size, 0, _subframe([index], 16, 'constant')))
        if index == 0:
            data[-1] ^= 1
    header = bytearray(_prefix(size * count, size))
    header[4] = 0  # STREAMINFO is followed by a final SEEKTABLE.
    path = folder / 'dense.flac'
    path.write_bytes(header + b'\x83' + len(table).to_bytes(3, 'big') + table + data)
    jumps = [(512, 0), (1, 0), (1023, 32), (3, 17), (511, 1), (1024, 64)]
    commands = bytearray()
    expected = bytearray(status(0, count * size, 48000))
    for index, delta in jumps:
        frame = index * size + delta
        commands.extend(b'j' + struct.pack('<I', frame) + b'.')
        expected.extend(status(frame, count * size, 48000))
        expected.extend(status(frame + 960, count * size, 48000, struct.pack('<hh', index, index) * 960))
    result = subprocess.run([binary, '--control', str(path)], input=commands, capture_output=True, timeout=10)
    if result.returncode or result.stdout != expected:
        raise AssertionError(f'Dense SEEKTABLE mismatch: exit {result.returncode}, {len(result.stdout)} bytes')
    print(f'{len(jumps)} dense-table seeks passed ({count} checkpoints)')


def main(binary):
    lib = ctypes.CDLL('libFLAC.so.12')
    total = 0
    with tempfile.TemporaryDirectory() as folder:
        check_dense_table(binary, Path(folder))
        for rate in RATES:
            for channels, bits in ((1, 16), (2, 24)):
                total += check_track(binary, lib, Path(folder), rate, channels, bits)
    print(f'{total} paused FLAC seeks matched sequential WAV PCM ({len(RATES)} sample rates)')


if __name__ == '__main__':
    main(str(Path(sys.argv[1]).resolve()))
