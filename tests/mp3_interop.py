"""Offline WSL cross-check of Rattle's MPEG-1 Layer III decoder.

Usage: python3 tests/mp3_interop.py /path/to/rattleplayer [--reference-only]
LAME and mpg123 run in the test process only. Inputs are deterministic synthetic
signals, never music or user files. No audio device is opened. Untagged input
intentionally keeps encoder padding and decoder delay in both PCM timelines.
"""
from array import array
import argparse
import ctypes as c
import math
from pathlib import Path
import random
import struct
import subprocess
import tempfile
import time

from check import chunk, fmt, riff, status


PTR, INT, LONG, SIZE = c.c_void_p, c.c_int, c.c_long, c.c_size_t
MONO, STEREO, JOINT = 3, 0, 1
MODES = {MONO: 'mono', STEREO: 'stereo', JOINT: 'joint-MS'}


def bind(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
    return fn


def signal(rate, mode, clipping):
    rng = random.Random(rate + mode)
    left, right = array('h'), array('h')
    for i in range(rate * 3 // 5 + 117):
        time = i / rate
        if clipping:
            # Sharp square-wave edges exercise saturation in the synthesis bank.
            a = b = 32767 if (i // 47) % 2 else -32768
        elif time < 0.12:
            a, b = 12000 * math.sin(2 * math.pi * 953 * time), 0
        elif time < 0.24:
            a, b = 0, 11000 * math.sin(2 * math.pi * 1637 * time)
        elif time < 0.38:
            a = rng.randrange(-8000, 8001)
            b = a + rng.randrange(-700, 701)
        elif time < 0.49:
            a = 20000 if i % 701 == 0 else 0
            b = -15000 if i % 601 == 0 else 0
        else:
            a = b = 9000 * math.sin(2 * math.pi * 367 * time)
        left.append(round(a))
        right.append(round(b))
    return left, right


def encode(lib, rate, mode, vbr, clipping=False, *, tagged=False, protected=False):
    handle = bind(lib, 'lame_init', PTR)()
    if not handle:
        raise RuntimeError('lame_init failed')
    try:
        settings = [('num_channels', 1 if mode == MONO else 2), ('in_samplerate', rate),
                    ('out_samplerate', rate), ('mode', mode), ('bWriteVbrTag', int(tagged)),
                     ('error_protection', int(protected)), ('VBR', 4 if vbr else 0)]
        settings.append(('VBR_q', 4) if vbr else ('brate', 96 if mode == MONO else 160))
        if mode == JOINT:
            settings.append(('force_ms', 1))
        for name, value in settings:
            if bind(lib, 'lame_set_' + name, INT, PTR, INT)(handle, value) != 0:
                raise RuntimeError(f'LAME rejected {name}={value}')
        if bind(lib, 'lame_init_params', INT, PTR)(handle) < 0:
            raise RuntimeError('lame_init_params failed')
        left, right = signal(rate, mode, clipping)
        buf = c.create_string_buffer(2 * len(left) + 16384)
        n = bind(lib, 'lame_encode_buffer', INT, PTR, PTR, PTR, INT, PTR, INT)(
            handle, left.buffer_info()[0], right.buffer_info()[0], len(left), buf, len(buf))
        if n < 0:
            raise RuntimeError(f'LAME encode error {n}')
        tail = bind(lib, 'lame_encode_flush', INT, PTR, PTR, INT)(handle, c.byref(buf, n), len(buf)-n)
        if tail < 0:
            raise RuntimeError(f'LAME flush error {tail}')
        if tagged:
            tag = c.create_string_buffer(2048)
            size = bind(lib, 'lame_get_lametag_frame', SIZE, PTR, PTR, SIZE)(handle, tag, len(tag))
            if not 36 < size <= len(tag) or tag.raw[36:40] not in (b'Xing', b'Info'):
                raise AssertionError('No usable LAME Xing/Info frame')
            delay = bind(lib, 'lame_get_encoder_delay', INT, PTR)(handle)
            padding = bind(lib, 'lame_get_encoder_padding', INT, PTR)(handle)
            return tag.raw[:size], buf.raw[size:n+tail], delay, padding, len(left)
        return buf.raw[:n+tail]
    finally:
        bind(lib, 'lame_close', INT, PTR)(handle)


def inspect_frames(data, rate, mode, vbr, protected=False):
    # Boundaries and duration are determined independently of both decoders.
    offset = count = reservoir = ms = 0
    rates = set()
    while offset < len(data):
        header = data[offset:offset+4]
        if len(header) != 4 or header[:2] != (b'\xff\xfa' if protected else b'\xff\xfb'):
            raise AssertionError(f'Expected untagged MPEG-1 Layer III at byte {offset}')
        code = header[2] >> 4
        actual_rate = (44100, 48000, 32000, 0)[(header[2] >> 2) & 3]
        if not 1 <= code <= 14 or actual_rate != rate or header[3] >> 6 != mode:
            raise AssertionError(f'Unexpected MP3 header {header.hex()} at {offset}')
        kbps = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)[code]
        size = 144000 * kbps // rate + ((header[2] >> 1) & 1)
        frame = data[offset:offset+size]
        side_start = 6 if protected else 4
        side_end = side_start + (17 if mode == MONO else 32)
        if len(frame) != size or (not count and frame[side_end:side_end+4] in (b'Xing', b'Info')):
            raise AssertionError('Truncated or tagged synthetic fixture')
        reservoir += bool(frame[side_start] or frame[side_start+1] & 128)
        ms += mode == JOINT and bool(header[3] & 32)
        offset += size
        count += 1
        rates.add(kbps)
    if count < 8 or not reservoir or (mode == JOINT and not ms) or (len(rates) > 1) != vbr:
        raise AssertionError(f'Insufficient coverage: frames={count}, reservoir={reservoir}, MS={ms}, kbps={rates}')
    return count * 1152


def reference(lib, path, rate, channels, frames):
    handle = bind(lib, 'mpg123_new', PTR, c.c_char_p, c.POINTER(INT))(None, None)
    if not handle:
        raise RuntimeError('mpg123_new failed')
    try:
        param = bind(lib, 'mpg123_param', INT, PTR, INT, LONG, c.c_double)
        # MPG123_REMOVE_FLAGS / MPG123_GAPLESS; MPG123_RVA / MPG123_RVA_OFF.
        if param(handle, 13, 0x40, 0.0) or param(handle, 5, 0, 0.0):
            raise RuntimeError('Could not disable gapless trimming and ReplayGain')
        if bind(lib, 'mpg123_open', INT, PTR, c.c_char_p)(handle, bytes(path)):
            raise RuntimeError('mpg123_open failed')
        hz, ch, encoding = LONG(), INT(), INT()
        getformat = bind(lib, 'mpg123_getformat', INT, PTR, c.POINTER(LONG), c.POINTER(INT), c.POINTER(INT))
        if getformat(handle, c.byref(hz), c.byref(ch), c.byref(encoding)) or (
                hz.value, ch.value, encoding.value) != (rate, channels, 0xd0):  # signed 16-bit on x86-64
            raise AssertionError(f'Unexpected reference format {hz.value}/{ch.value}/{encoding.value:#x}')
        read = bind(lib, 'mpg123_read', INT, PTR, PTR, SIZE, c.POINTER(SIZE))
        buf, n, raw = c.create_string_buffer(16384), SIZE(), bytearray()
        while True:
            result = read(handle, buf, len(buf), c.byref(n))
            raw.extend(buf.raw[:n.value])
            if result == -12:  # MPG123_DONE
                break
            if result != 0 or not n.value or len(raw) > frames * channels * 2:
                raise RuntimeError(f'Unexpected mpg123_read result {result} after {len(raw)} bytes')
        if len(raw) != frames * channels * 2 or not any(raw):
            raise AssertionError(f'Reference PCM length {len(raw)}, expected {frames * channels * 2}, or silent')
        return bytes(raw)
    finally:
        bind(lib, 'mpg123_delete', None, PTR)(handle)


def run(args, data, label):
    proc = subprocess.run(args, input=data, capture_output=True, timeout=30)
    if proc.returncode:
        raise AssertionError(f'{label}: exit {proc.returncode}, {len(proc.stdout)} bytes; {proc.stderr[:300]!r}')
    return proc.stdout


def compare(label, actual, expected):
    if len(actual) != len(expected):
        raise AssertionError(f'{label}: {len(actual)//4} frames; expected {len(expected)//4}')
    summaries = []
    for channel in (0, 1):
        got = array('h', actual)[channel::2]
        want = array('h', expected)[channel::2]
        errors = [abs(a-b) for a, b in zip(got, want)]
        peak = max(errors)
        power = sum(x*x for x in want)
        noise = sum(x*x for x in errors)
        snr = 10 * math.log10(max(1, power) / noise) if noise else math.inf
        if snr < 70 or peak > 8:
            where = errors.index(peak)
            first = next((i for i, e in enumerate(errors) if e > 8), where)
            raise AssertionError(f'{label}: channel {channel}, SNR {snr:.2f} dB, first large error at {first}, '
                                 f'peak {peak} at {where} (got {got[where]}, expected {want[where]})')
        summaries.append(f'{snr:.1f}dB/{peak}LSB')
    return ', '.join(summaries)


def check_seeks(binary, path, rate, frames, pcm, label):
    quantum = rate // math.gcd(rate, 48000)
    block = rate // 50
    commands = bytearray()
    expected = bytearray(status(0, frames, rate))
    previous = 0
    jumps = (frames // 2 + 11, 1151, frames * 3 // 4, 0, frames - 1)
    for target in jumps:
        pos = target // quantum * quantum
        end = min(frames, pos + block)
        commands.extend(b' j' + struct.pack('<I', target) + b'. .')
        expected.extend(status(previous, frames, rate, flags=1))
        expected.extend(status(pos, frames, rate, flags=1) * 2)
        expected.extend(status(pos, frames, rate))
        expected.extend(status(end, frames, rate, pcm[4*(pos*48000//rate):4*((end*48000+rate-1)//rate)]))
        previous = end
    result = run([binary, '--control', path], commands, label + ' control')
    if result != expected:
        diff = next((i for i, (a, b) in enumerate(zip(result, expected)) if a != b), min(len(result), len(expected)))
        raise AssertionError(f'{label}: seek/control mismatch at byte {diff}, {len(result)} vs {len(expected)} bytes')
    return len(jumps)


def tagged_checks(binary, lame, mpg, path):
    for rate, vbr in ((48000, False), (44100, True)):
        tag, stream, delay, padding, frames = encode(lame, rate, JOINT, vbr, tagged=True)
        full = inspect_frames(stream, rate, JOINT, vbr)
        if delay + frames + padding != full:
            raise AssertionError('Invalid encoder delay/length')
        path.write_bytes(stream)
        raw = reference(mpg, path, rate, 2, full)
        start = (delay + 529) * 4
        wav = riff(fmt(2, rate) + chunk(b'data', raw[start:start+4*frames]))
        expected = run([binary], wav, 'gapless WAV')
        # The first audio frame crosses a 64 KiB file-cache boundary.
        length = 65536 - len(tag) - 10 - 2
        encoded = bytes((length >> shift) & 127 for shift in (21,14,7,0))
        data = b'ID3\4\0\0' + encoded + bytes(length) + tag + stream + b'TAG' + bytes(125)
        path.write_bytes(data)
        actual = run([binary, '--file', path], b'', 'tagged file')
        if actual != run([binary], data, 'tagged stdin'):
            raise AssertionError('Tagged file and stdin produced different PCM')
        stats = compare('gapless', actual, expected)
        check_seeks(binary, path, rate, frames, actual, 'gapless')
        print(f'{rate} Hz {tag[36:40].decode()}: {frames} trimmed frames, {stats}, 5 seeks OK')

    # Measure file-mode CPU + I/O wall time; don't conflate it with device latency.
    path.write_bytes(stream * 16)
    begin = time.perf_counter()
    result = run([binary, '--file', path], b'', 'long MP3')
    elapsed = time.perf_counter() - begin
    if len(result) != 4 * math.ceil(16 * full * 48000 / rate):
        raise AssertionError('Lost data across input cache boundaries')
    duration = len(result) / 192000
    print(f'File decode: {duration:.3f} s in {elapsed:.3f} s ({duration/elapsed:.2f}x realtime, no device)')


def check(binary, reference_only):
    lame, mpg = c.CDLL('libmp3lame.so.0'), c.CDLL('libmpg123.so.0')
    if bind(mpg, 'mpg123_init', INT)():
        raise RuntimeError('mpg123_init failed')
    cases = [(rate, mode, vbr, False, False) for rate in (48000, 44100, 32000)
             for mode in (MONO, STEREO, JOINT) for vbr in (False, True)]
    cases.append((48000, MONO, False, True, False))
    cases.extend([(48000, MONO, False, False, True), (44100, JOINT, True, False, True)])
    jumps = 0
    failures = []
    try:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '对照 test.mp3'
            for rate, mode, vbr, clipping, protected in cases:
                label = f'{rate} Hz {MODES[mode]} {"VBR" if vbr else "CBR"}' + (' clip' if clipping else '')
                if protected:
                    label += ' CRC'
                channels = 1 if mode == MONO else 2
                data = encode(lame, rate, mode, vbr, clipping, protected=protected)
                frames = inspect_frames(data, rate, mode, vbr, protected)
                path.write_bytes(data)
                raw = reference(mpg, path, rate, channels, frames)
                if clipping and not {-32768, 32767} <= set(array('h', raw)):
                    raise AssertionError('Clipping fixture did not reach both limits')
                wav = riff(fmt(channels, rate) + chunk(b'data', raw))
                expected = run([binary], wav, label + ' WAV')
                if len(expected) != 4 * ((frames * 48000 + rate - 1) // rate):
                    raise AssertionError(f'{label}: incorrect reference WAV output duration')
                if reference_only:
                    print(f'{label}: {frames//1152} frames, reference + WAV OK')
                    continue
                try:
                    actual = run([binary], data, label)
                    result = compare(label, actual, expected)
                    jumps += check_seeks(binary, path, rate, frames, actual, label)
                    if protected:
                        bad = data[:4] + bytes([data[4] ^ 1]) + data[5:]
                        rejected = subprocess.run([binary], input=bad, capture_output=True, timeout=5)
                        if rejected.returncode != 1 or rejected.stdout:
                            raise AssertionError(label + ': bad CRC accepted or partial PCM leaked')
                    print(f'{label}: {result}, seeks OK')
                except (AssertionError, subprocess.TimeoutExpired) as error:
                    failures.append(str(error))
            if not reference_only and not failures:
                tagged_checks(binary, lame, mpg, path)
    finally:
        bind(mpg, 'mpg123_exit', None)()
    if failures:
        raise SystemExit(f'{len(failures)}/{len(cases)} MP3 cases failed:\n' + '\n'.join(failures))
    if reference_only:
        print(f'{len(cases)} MP3 reference fixtures validated; Rattle MP3 decoding NOT tested')
    else:
        print(f'{len(cases)} raw + 2 tagged MP3 comparisons and {jumps + 10} paused seeks passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('--reference-only', action='store_true', help='exercise the reference and WAV path only')
    options = parser.parse_args()
    check(options.binary.resolve(), options.reference_only)
