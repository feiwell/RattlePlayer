"""With no argument, compile the shared source using a Rust test adapter.
With a binary path, run exactly the same vectors against the Rattle build.
"""
from pathlib import Path
from functools import lru_cache
import math
import os
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def chunk(tag, data):
    return tag + struct.pack('<I', len(data)) + data + b'\0' * (len(data) % 2)


def riff(body):
    return b'RIFF' + struct.pack('<I', len(body) + 4) + b'WAVE' + body


def fmt(channels=2, rate=48000, bits=16, code=1, align=None, byte_rate=None):
    width = channels * (bits // 8)
    return chunk(b'fmt ', struct.pack('<HHIIHH', code, channels, rate,
                 byte_rate or rate * width, align or width, bits))


@lru_cache(None)
def weights(rate, fraction):
    cutoff = 0.92 * min(1, 48000 / rate)
    coeff = []
    for k in range(-31, 33):
        angle = math.pi * (k - fraction / 48000)
        sinc = math.sin(cutoff * angle) / angle if angle else cutoff
        coeff.append(sinc * (0.42 + 0.5 * math.cos(angle / 32) + 0.08 * math.cos(angle / 16)))
    factor = (1 << 24) / sum(coeff)
    taps = [round(c * factor) for c in coeff]
    taps[31] += (1 << 24) - sum(taps)
    return taps


def reference(samples, channels, rate):
    # Whole-track convolution at absolute timestamps, no block state or seeks.
    frames = list(struct.iter_unpack('<' + 'h' * channels, samples))
    padded = [frames[0]] * 31 + frames + [frames[-1]] * 32
    output = bytearray()
    for t in range(0, len(frames) * 48000, rate):
        i, frac = divmod(t, 48000)
        window = padded[i:i+64]
        taps = weights(rate, frac)
        for c in (0, channels - 1):
            value = sum(x[c] * w for x, w in zip(window, taps))
            mag = (abs(value) + (1 << 23)) >> 24
            output.extend(struct.pack('<h', max(-32768, -mag) if value < 0 else min(32767, mag)))
    return bytes(output)


def extensible(channels=2, bits=24, code=1, valid=None, mask=3, guid_end=0x71):
    fields = fmt(channels, bits=bits, code=0xfffe)[8:]
    guid = struct.pack('<IHH', code, 0, 16) + bytes.fromhex('800000aa00389b') + bytes([guid_end])
    return chunk(b'fmt ', fields + struct.pack('<HHI', 22, valid or bits, mask) + guid)


RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 88200, 96000)


def format_cases():
    # Constant input must keep its level across all phases and block boundaries.
    encodings = [(8, 1, b'\x40', b'\xa0'), (16, 1, b'\0\xc0', b'\0\x20'),
                 (24, 1, b'\0\0\xc0', b'\0\0\x20'), (32, 1, b'\0\0\0\xc0', b'\0\0\0\x20'),
                 (32, 3, struct.pack('<f', -0.5), struct.pack('<f', 0.25))]
    for rate in RATES:
        for channels in (1, 2):
            for bits, code, left, right in encodings:
                length = rate // 25 + 7
                raw = (left if channels == 1 else left + right) * length
                data = riff(fmt(channels, rate, bits, code) + chunk(b'data', raw))
                pair = struct.pack('<hh', -16384, -16384 if channels == 1 else 8192)
                expected = pair * ((length * 48000 + rate - 1) // rate)
                yield f'{rate}Hz {channels}ch tag={code} bits={bits}', data, expected
    raw = b'\0\x80\xff'
    for tail in (chunk(b'data', raw), chunk(b'data', raw)[:-1]):
        yield 'unsigned 8-bit odd length', riff(fmt(1, bits=8) + tail), struct.pack('<6h', -32768, -32768, 0, 0, 32512, 32512)
    for bits in (24, 32):
        half = 1 << (bits - 17)
        peak = 1 << (bits - 1)
        values = [-peak, -half - 1, -half, 1 - half, half - 1, half, half + 1, peak - 1]
        raw = b''.join(v.to_bytes(bits // 8, 'little', signed=True) for v in values)
        expected = struct.pack('<8h', -32768, -1, -1, 0, 0, 1, 1, 32767)
        for header in (fmt(bits=bits), extensible(bits=bits)):
            yield f'PCM{bits} rounding/clamp', riff(header + chunk(b'data', raw)), expected
        yield 'partial wide frame', riff(fmt(bits=bits) + chunk(b'data', raw[:-1])), None
    floats = struct.pack('<8f', -2, -1, -0.5, -1/65536, 1/65536, 0.5, 1, 2)
    expected = struct.pack('<8h', -32768, -32768, -16384, -1, 1, 16384, 32767, 32767)
    for header in (fmt(bits=32, code=3), extensible(bits=32, code=3)):
        yield 'float32 clipping', riff(header + chunk(b'fact', struct.pack('<I', 4)) + chunk(b'data', floats)), expected
    for value in (math.nan, math.inf, -math.inf):
        yield 'nonfinite float', riff(fmt(bits=32, code=3) + chunk(b'data', struct.pack('<ff', 0, value))), None
    for header in (extensible(mask=4), extensible(valid=20), extensible(guid_end=0),
                   extensible(code=2), fmt(bits=32, code=0xfffe), fmt(bits=64, code=3),
                   fmt(bits=24, align=4), fmt(bits=24, byte_rate=192000)):
        yield 'bad extended format', riff(header + chunk(b'data', bytes(48))), None


def cases():
    stereo = bytes(range(256)) * 50
    data = chunk(b'data', stereo)
    valid = riff(fmt() + data)
    yield 'stereo', valid, stereo
    mono = struct.pack('<5h', -32768, -1, 0, 1, 32767) * 501
    doubled = b''.join(mono[i:i+2] * 2 for i in range(0, len(mono), 2))
    yield 'mono', riff(fmt(1) + chunk(b'data', mono)), doubled
    yield 'odd padding', riff(chunk(b'JUNK', b'x' * 4097) + fmt() + data), stereo
    yield 'wrong signature', b'RF64' + valid[4:], None
    yield 'wrong form', valid[:8] + b'AVI ' + valid[12:], None
    yield 'short header', valid[:10], None
    yield 'truncated audio', valid[:-1], None
    yield 'bad chunk size', riff(fmt() + b'data\xff\xff\xff\xff'), None
    yield 'missing data', riff(fmt()), None
    yield 'fmt after data', riff(data + fmt()), None
    yield 'duplicate fmt', riff(fmt() + fmt() + data), None
    yield 'short fmt', riff(chunk(b'fmt ', bytes(14)) + data), None
    yield 'partial frame', riff(fmt() + chunk(b'data', b'ab')), None
    yield 'empty', riff(fmt() + chunk(b'data', b'')), None
    for key, val in [('rate', 12345), ('bits', 20), ('channels', 3),
                     ('code', 3), ('align', 1), ('byte_rate', 123)]:
        yield 'invalid ' + key, riff(fmt(**{key: val}) + data), None
    yield '44100 bad byte rate', riff(fmt(rate=44100, byte_rate=192000) + data), None
    yield '44100 partial stereo', riff(fmt(rate=44100) + chunk(b'data', b'ab')), None
    yield '44100 truncated', riff(fmt(rate=44100) + data)[:-1], None
    for channels, samples in [(1, mono), (2, stereo)]:
        header = fmt(channels, rate=44100)
        for length in (1, 2, 146, 147, 148, 881, 882, 883, 2401):
            raw = samples[:length * channels * 2]
            source = riff(header + chunk(b'data', raw))
            yield f'44100 {channels}ch {length} frames', source, reference(raw, channels, 44100)
    # One full second must yield 48000 frames.
    ramp = b''.join(struct.pack('<hh', i % 1000, -(i % 1000)) for i in range(44100))
    yield '44100 one second', riff(fmt(rate=44100) + chunk(b'data', ramp)), reference(ramp, 2, 44100)
    yield from format_cases()


def status(pos, frames, rate, pcm=b'', volume=100, flags=0):
    return struct.pack('<IIIHBB', pos, frames, rate, len(pcm), volume, flags) + pcm


def control_cases():
    # Layout is deliberately not the common 44-byte header. Seeking must take
    # skipped chunks and odd padding into account and discard stale lookahead.
    for rate in (44100, 48000):
        for channels in (1, 2):
            block = rate // 50
            frames = 3 * block + 1
            raw = bytes((i * 37 + i // 17) % 256 for i in range(frames * channels * 2))
            source = riff(chunk(b'JUNK', b'abc') + fmt(channels, rate) + chunk(b'data', raw))
            if rate == 44100:
                pcm = reference(raw, channels, rate)
            elif channels == 1:
                pcm = b''.join(raw[i:i+2] * 2 for i in range(0, len(raw), 2))
            else:
                pcm = raw

            def packet(pos, audio=b'', volume=100, flags=0):
                return status(pos, frames, rate, audio, volume, flags)

            start = packet(0)
            first = packet(block, pcm[:3840])
            yield 'through EOF', source, b'....', (
                start + first + packet(2 * block, pcm[3840:7680])
                + packet(3 * block, pcm[7680:11520]) + packet(frames, pcm[11520:]))
            paused = packet(block, flags=1)
            middle = block * 3 // 2
            yield 'pause seek resume', source, b'. .5 .0.q', (
                start + first + paused * 2 + packet(middle, flags=1) + packet(middle)
                + packet(middle + block, pcm[5760:9600]) + start + first)
            yield 'mute restore', source, b'm.m.q', (
                start + packet(0, flags=2) + packet(block, bytes(3840), flags=2)
                + packet(block) + packet(2*block, pcm[3840:7680]))
            yield 'clamp seeks', source, b'.ad', start + first + start + packet(frames)
            yield 'truncated block', source[:-1], b'....', None
    raw = struct.pack('<6h', -32768, 32767, -1, 1, -101, 101)
    source = riff(fmt() + chunk(b'data', raw))
    steps = b''.join(status(0, 3, 48000, volume=v) for v in range(100, 49, -5))
    half = struct.pack('<6h', -16384, 16384, -1, 1, -51, 51)
    yield 'signed gain', source, b'-'*10 + b'mm.', (
        steps + status(0, 3, 48000, volume=50, flags=2) + status(0, 3, 48000, volume=50)
        + status(3, 3, 48000, half, 50))
    levels = [100, 100] + list(range(95, -1, -5)) + [0]
    yield 'gain limits', source, b'+' + b'-'*21 + b'.', (
        b''.join(status(0, 3, 48000, volume=v) for v in levels) + status(3, 3, 48000, bytes(12), 0))
    yield 'invalid command', source, b'?', None
    yield 'bad file', b'bad', b'q', None
    yield 'lost controller', source, b' ', None
    yield 'desktop precise gain', source, b'v\x25.', (
        status(0, 3, 48000) + status(0, 3, 48000, volume=37)
        + status(3, 3, 48000, struct.pack('<6h', -12124, 12124, 0, 0, -37, 37), 37))
    yield 'desktop frame seek', source, b' j' + struct.pack('<I', 1) + b' .', (
        status(0, 3, 48000) + status(0, 3, 48000, flags=1) + status(1, 3, 48000, flags=1)
        + status(1, 3, 48000) + status(3, 3, 48000, raw[4:]))
    yield 'desktop seek past EOF', source, b'j' + b'\xff'*4, status(0, 3, 48000) + status(3, 3, 48000)
    for command in (b'v', b'v\x65', b'j\x01\x02\x03'):
        yield 'desktop invalid payload', source, command, None
    frames = 48000 * 6
    raw = bytes(48000 * 5 * 4) + b'\x01\x02\x03\x04' * 48000
    start = status(0, frames, 48000)
    yield 'relative seek', riff(fmt() + chunk(b'data', raw)), b'd.a.q', (
        start + status(240000, frames, 48000) + status(240960, frames, 48000, raw[-3840:])
        + status(960, frames, 48000) + status(1920, frames, 48000, bytes(3840)))


    for rate in RATES:
        if rate == 48000:
            continue
        # Compare two 24-bit stereo blocks after a jump with continuous playback.
        frames = rate // 8 + 13
        raw = bytes((i * 19 + i // 41) % 256 for i in range(frames * 4))
        wide = b''.join(b'\0' + raw[i:i+2] for i in range(0, len(raw), 2))
        wave = riff(fmt(rate=rate, bits=24) + chunk(b'data', wide))
        pcm = reference(raw, 2, rate)
        gcd = math.gcd(rate, 48000)
        quantum = rate // gcd
        block = quantum * (960 // (48000 // gcd))
        target = frames // 2 // quantum * quantum
        expected = status(0, frames, rate) + status(target, frames, rate)
        for pos in (target, target + block):
            begin, end = pos * 48000 // rate, (pos + block) * 48000 // rate
            expected += status(pos + block, frames, rate, pcm[4*begin:4*end])
        yield f'{rate}Hz seek FIR context', wave, b'5..q', expected


def check_spectrum(binary):
    # Independent of the coefficient formula. Measure tone gain and aliased energy.
    for rate, frequency in [(44100, 16000), (96000, 1000), (96000, 30000), (88200, 32000)]:
        raw = b''.join(struct.pack('<h', round(20000 * math.sin(2 * math.pi * frequency * i / rate)))
                       for i in range(rate // 5))
        source = riff(fmt(1, rate) + chunk(b'data', raw))
        result = subprocess.run([str(binary)], input=source, capture_output=True, timeout=5, check=True)
        if len(result.stdout) != 9600 * 4:
            raise SystemExit(f'FAIL duration at {rate} Hz')
        samples = [v for v, _ in struct.iter_unpack('<hh', result.stdout)][480:-480]
        ratio = math.sqrt(2 * sum(v*v for v in samples) / len(samples)) / 20000
        print(f'{rate} Hz input, {frequency} Hz tone: output/input RMS {ratio:.7f}')
        if (frequency < 24000 and abs(ratio - 1) > 0.005) or (frequency > 24000 and ratio > 0.001):
            raise SystemExit('FAIL passband gain or alias rejection')


def check_pcm_file(binary, path):
    # Native-rate file reads may span multiple 20 ms blocks. Ensure the last
    # short block and a truncation *inside* a batch behave like streaming.
    count = 0
    for channels in (1, 2):
        stride = 2*channels
        frames = 960*19+13
        raw = (bytes(range(256)) * ((frames*stride+255)//256))[:frames*stride]
        pcm = raw if channels == 2 else b''.join(raw[i:i+2]*2 for i in range(0,len(raw),2))
        wav = riff(fmt(channels) + chunk(b'data', raw))
        for missing in (0, 1, 13*stride, 13*stride+1, (frames-961)*stride+1, len(raw)):
            path.write_bytes(wav[:len(wav)-missing])
            result = subprocess.run([str(binary), '--file', str(path)], capture_output=True, timeout=5)
            complete = (len(raw)-missing)//(960*stride)
            expected = pcm[:complete*960*4] if missing else pcm
            if result.returncode != int(missing != 0) or result.stdout != expected:
                raise SystemExit(f'FAIL PCM file, channels={channels} missing={missing}: '
                                 f'status={result.returncode} bytes={len(result.stdout)}')
            count += 1
    print(f'{count} PCM file batch and truncation cases passed: {binary.name}')


def check(binary):
    total = 0
    for name, source, expected in cases():
        run = subprocess.run([str(binary)], input=source, capture_output=True, timeout=5)
        if run.returncode != int(expected is None) or (expected is not None and run.stdout != expected):
            raise SystemExit(f'FAIL {name}: status {run.returncode}, {len(run.stdout)} bytes, {run.stderr!r}')
        total += 1
    print(f'{total} WAV cases passed: {binary.name}')
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / '测试 track.wav'
        check_pcm_file(binary, path)
        for count, (name, source, commands, expected) in enumerate(control_cases(), 1):
            path.write_bytes(source)
            run = subprocess.run([str(binary), '--control', str(path)], input=commands,
                                 capture_output=True, timeout=5)
            if run.returncode != int(expected is None) or (expected is not None and run.stdout != expected):
                raise SystemExit(f'FAIL control #{count} {name}: status {run.returncode}, {len(run.stdout)} bytes, {run.stderr!r}')
        print(f'{count} control cases passed: {binary.name}')
    check_spectrum(binary)
    from pcm_file_vectors import check_pcm_fir
    check_pcm_fir(binary)
    from flac_vectors import check_flac
    check_flac(binary)
    from mp3_vectors import check_mp3
    check_mp3(binary)
    from video_vectors import check_video
    check_video(binary)
    from avc_vectors import check_avc
    check_avc(binary)
    from profile_vectors import check_profiles
    check_profiles(binary)
    from avc_parallel_vectors import check_avc_parallel
    check_avc_parallel(binary)
    from mkv_vectors import check_mkv
    check_mkv(binary)
    from multitrack_vectors import check_multitrack
    check_multitrack(binary)
    from hevc_vectors import check_hevc
    check_hevc(binary)
    from hevc_b_vectors import check_hevc_b
    check_hevc_b(binary)
    from hevc10_vectors import check_hevc10
    check_hevc10(binary)
    from color_vectors import check_color
    check_color(binary)
    from avc_color_vectors import check_avc_color
    check_avc_color(binary)
    from mp4_color_vectors import check_mp4_color
    check_mp4_color(binary)
    from mkv_color_vectors import check_mkv_color
    check_mkv_color(binary)
    from ebml_bounds_vectors import check_ebml_bounds
    check_ebml_bounds(binary)
    from nal_vectors import check_nal
    check_nal(binary)
    from hevc_hrd_vectors import check_hevc_hrd
    check_hevc_hrd(binary)
    from hevc_slices_vectors import check_hevc_slices
    check_hevc_slices(binary)
    from hevc_slice_invalid import check_slice_invalid
    check_slice_invalid(binary)
    from hevc_wpp_vectors import check_hevc_wpp
    check_hevc_wpp(binary)
    from sdr_preview_vectors import check_sdr_preview
    check_sdr_preview(binary)
    from mp4_aspect_vectors import check_mp4_aspect
    check_mp4_aspect(binary)
    from mkv_aspect_vectors import check_mkv_aspect
    check_mkv_aspect(binary)


if __name__ == '__main__':
    simd = sys.argv[1:] == ['--simd']
    if len(sys.argv) == 2 and not simd:
        check(Path(sys.argv[1]).resolve())
    elif len(sys.argv) == 1 or simd:
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / ('host.exe' if os.name == 'nt' else 'host')
            from rust_host import compile_host
            unit = exe.with_name('unit'+exe.suffix)
            compile_host(unit, unit=True, simd=simd)
            subprocess.run([unit], check=True)
            compile_host(exe, simd=simd)
            check(exe)
    else:
        raise SystemExit('Usage: python tests/check.py [--simd | EXECUTABLE]')
