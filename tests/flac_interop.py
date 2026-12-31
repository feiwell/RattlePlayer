"""Optional WSL test. Only encode synthetic samples with the local libFLAC.

No external decoder: identical integer samples are wrapped as WAV and FLAC,
then the two Rattle outputs are compared, including the shared FIR stage.
"""
import ctypes as c
import math
from pathlib import Path
import random
import subprocess
import sys
import tempfile

from check import chunk, fmt, riff


def encode(lib, path, values, rate, channels, bits, level):
    lib.FLAC__stream_encoder_new.restype = c.c_void_p
    enc = lib.FLAC__stream_encoder_new()
    if not enc:
        raise MemoryError('test encoder')

    def call(name, result, types=(), *args):
        fn = getattr(lib, 'FLAC__stream_encoder_' + name)
        fn.restype = result
        fn.argtypes = [c.c_void_p, *types]
        return fn(enc, *args)

    try:
        for key, value in [('streamable_subset', 0), ('channels', channels), ('sample_rate', rate),
                           ('bits_per_sample', bits), ('compression_level', level)]:
            if not call('set_' + key, c.c_int, [c.c_uint], value):
                raise ValueError(key)
        if call('init_file', c.c_int, [c.c_char_p, c.c_void_p, c.c_void_p], str(path).encode(), None, None):
            raise RuntimeError('encoder init')
        pcm = (c.c_int32 * len(values))(*values)
        if not call('process_interleaved', c.c_int, [c.POINTER(c.c_int32), c.c_uint], pcm, len(values)//channels):
            raise RuntimeError('encoder process')
        if not call('finish', c.c_int):
            raise RuntimeError('encoder finish')
    finally:
        call('delete', None)


def test(binary):
    lib = c.CDLL('libFLAC.so.12.1.0')
    rng = random.Random(962)
    total = 0
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / 'reference.flac'
        for rate, channels, bits in [(8000, 1, 8), (48000, 1, 16), (44100, 2, 16),
                                     (48000, 2, 24), (96000, 2, 24), (48000, 2, 32)]:
            values = []
            amplitude = 1 << (bits - 2)
            for i in range(rate + 123):
                v = int(amplitude * math.sin(0.043*i) + 0.35*amplitude*math.cos(0.0143*i))
                if rate // 3 < i < rate // 2:
                    v = rng.randrange(-amplitude, amplitude)
                values.append(v)
                if channels == 2:
                    values.append(v + rng.randrange(-15, 16))
            raw = (bytes(x+128 for x in values) if bits == 8 else
                   b''.join(x.to_bytes(bits//8, 'little', signed=True) for x in values))
            wav = riff(fmt(channels, rate, bits) + chunk(b'data', raw))
            expected = subprocess.run([binary], input=wav, capture_output=True, check=True, timeout=10).stdout
            for level in (0, 5, 8):
                encode(lib, path, values, rate, channels, bits, level)
                result = subprocess.run([binary], input=path.read_bytes(), capture_output=True, timeout=10)
                if result.returncode or result.stdout != expected:
                    raise AssertionError((rate, channels, bits, level, result.returncode, len(result.stdout), len(expected)))
                total += 1
            print(f'{rate} Hz {channels}ch {bits}-bit: levels 0/5/8 match WAV byte-for-byte')
    print(f'{total} independently encoded FLAC cases passed')


if __name__ == '__main__':
    test(sys.argv[1])
