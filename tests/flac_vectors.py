"""Deterministic native FLAC fixtures. No third-party encoder or audio files.

The oracle is the input samples, never a decode of the generated bitstream.
Run directly with an executable, or call check_flac from the normal test suite.
"""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile


def _crc(data, width):
    poly = {8: 0x107, 16: 0x18005}[width]
    value = 0
    for byte in data:
        value ^= byte << (width - 8)
        for _ in range(8):
            value <<= 1
            if value >> width:
                value ^= poly
    return value


def _bits(value, width):
    if not width:
        assert not value
        return ''
    assert -(1 << (width - 1)) <= value < (1 << width)
    return format(value % (1 << width), f'0{width}b')


def _pack(bits):
    bits += '0' * (-len(bits) % 8)
    return int(bits, 2).to_bytes(len(bits) // 8, 'big')


def _residuals(errors, count, order, rice2, params):
    # None means an escape partition, with width zero for all-zero residuals.
    kbits = 5 if rice2 else 4
    length = count // len(params)
    assert count % len(params) == 0 and length > order
    assert len(params) in (1, 2, 4, 8)
    data = [_bits(int(rice2), 2), _bits(len(params).bit_length() - 1, 4)]
    for index, k in enumerate(params):
        values = errors[max(0, index*length - order):(index+1)*length - order]
        if k is None:
            width = max((v if v >= 0 else ~v).bit_length() for v in values) + 1 if any(values) else 0
            data.extend(['1' * kbits, _bits(width, 5)])
            data.extend(_bits(v, width) for v in values)
        else:
            data.append(_bits(k, kbits))
            for v in values:
                folded = 2*v if v >= 0 else -2*v - 1
                data.append('0' * (folded >> k) + '1' + _bits(folded % (1 << k), k))
    return ''.join(data)


def _subframe(samples, depth, mode='raw', *, wasted=0, shift=0, rice2=False, params=(3,)):
    values = [x >> wasted for x in samples]
    width = depth - wasted
    assert all(y << wasted == x for x, y in zip(samples, values))
    assert all(-(1 << (width-1)) <= y < (1 << (width-1)) for y in values)
    flags = '1' + '0'*(wasted-1) + '1' if wasted else '0'
    if mode == 'constant':
        assert all(v == values[0] for v in values)
        return '0000000' + flags + _bits(values[0], width)
    if mode == 'raw':
        return '0000001' + flags + ''.join(_bits(v, width) for v in values)
    if isinstance(mode, int):
        # Fixed predictors: encode the successive finite differences.
        order = mode
        errors = values
        for _ in range(order):
            errors = [b - a for a, b in zip(errors, errors[1:])]
        code = 8 + order
        extra = ''
    else:
        # LPC coefficients are stored most recent first.
        order = len(mode)
        errors = [values[i] - (sum(c*values[i-1-j] for j, c in enumerate(mode)) >> shift)
                  for i in range(order, len(values))]
        code = 31 + order
        precision = 8
        extra = _bits(precision-1, 4) + _bits(shift, 5) + ''.join(_bits(c, precision) for c in mode)
    warmup = ''.join(_bits(v, width) for v in values[:order])
    return (_bits(code, 7) + flags + warmup + extra
            + _residuals(errors, len(values), order, rice2, params))


def _frame(number, count, assignment, payload, *, variable=False, depth_code=0,
           rate_code=0, rate_bytes=b'', size_code=None):
    # Our test numbers are small enough to use Python's ordinary UTF-8 encoder.
    if size_code is None:
        size_code = 6 if count <= 256 else 7
    size_bytes = (count-1).to_bytes(size_code-5, 'big') if size_code in (6, 7) else b''
    header = (bytes([0xff, 0xf8 | variable, size_code << 4 | rate_code,
                     assignment << 4 | depth_code << 1])
              + chr(number).encode('utf-8') + size_bytes + rate_bytes)
    body = header + bytes([_crc(header, 8)]) + (payload if isinstance(payload, bytes) else _pack(payload))
    return body + _crc(body, 16).to_bytes(2, 'big')


def _prefix(count, block, channels=1, depth=16, rate=48000, *, minimum=None, padding=0):
    # Leave the optional frame-size hints and MD5 unset.
    packed = rate << 44 | (channels-1) << 41 | (depth-1) << 36 | count
    info = struct.pack('>HH6xQ16x', minimum or block, block, packed)
    last = b'\x81' + padding.to_bytes(3, 'big') + bytes(padding) if padding else b''
    return b'fLaC' + bytes([0 if padding else 128, 0, 0, 34]) + info + last


def silent_flac(rate=44100, frames=44100):
    """A seekable, mono PCM16 silent stream for device and GUI tests."""
    block = 4096
    payload = _subframe([0], 16, 'constant')
    return _prefix(frames, block, rate=rate) + b''.join(
        _frame(i // block, min(block, frames-i), 0, payload) for i in range(0, frames, block))


def _pcm(left, right=None, depth=16, rate=48000):
    if right is None:
        right = left

    def sample(x):
        if depth <= 16:
            return x << (16-depth)
        mag = (abs(x) + (1 << (depth-17))) >> (depth-16)
        return max(-32768, -mag) if x < 0 else min(32767, mag)

    raw = b''.join(struct.pack('<hh', sample(l), sample(r)) for l, r in zip(left, right))
    if rate == 48000:
        return raw
    from check import reference
    return reference(raw, 2, rate)


def _multiframe(rate):
    count, block = 8299, 1024
    left = [((17*i + i//29) % 1024) - 512 for i in range(count)]
    right = [l + (i % 17) - 8 for i, l in enumerate(left)]
    chunks = [_prefix(count, block, 2, rate=rate, padding=8193)]
    for i in range(0, count, block):
        l, r = left[i:i+block], right[i:i+block]
        payload = _subframe(l, 16, 1, params=(5,)) + _subframe(r, 16, (3, -1), shift=1, params=(5,))
        chunks.append(_frame(i // block, len(l), 1, payload))
    return b''.join(chunks), _pcm(left, right, rate=rate)


def cases():
    count = 64
    for depth, code in [(4, 0), (8, 1), (12, 2), (16, 4), (20, 5), (24, 6), (32, 7)]:
        peak = 1 << (depth-1)
        values = [-peak, -peak+1, -3, -1, 0, 1, 3, peak-1] * 8
        data = _prefix(count, count, depth=depth) + _frame(
            0, count, 0, _subframe(values, depth), depth_code=code, rate_code=10)
        yield f'raw signed {depth}', data, _pcm(values, depth=depth)

    values = [4*((i*13) % 27 - 13) for i in range(count)]
    for order in range(5):
        payload = _subframe(values, 16, order, wasted=2, params=(4, None, 3, 5))
        yield f'fixed {order} wasted bits', _prefix(count, count) + _frame(0, count, 0, payload), _pcm(values)
    for coeff in ((5, -2, 1), (7, -4, 2, -1) * 8):
        payload = _subframe(values, 16, coeff, shift=2, rice2=True, params=(16,))
        yield f'LPC order {len(coeff)} Rice2', _prefix(count, count) + _frame(0, count, 0, payload), _pcm(values)
    linear = [7*i-99 for i in range(count)]
    payload = _subframe(linear, 16, 2, params=(None, 0))
    yield 'zero-width escape and Rice0', _prefix(count, count) + _frame(0, count, 0, payload), _pcm(linear)

    for depth in (16, 24, 32):
        peak = 1 << (depth-1)
        left = [-peak, peak-1, -1, 1, 0, -15, 459, -928] * 8
        right = [peak-1, -peak, 0, -3, -1, 23, -463, -940] * 8
        side = [l-r for l, r in zip(left, right)]
        mid = [(l+r)//2 for l, r in zip(left, right)]
        for assignment, a, b in [(8, left, side), (9, side, right), (10, mid, side)]:
            payload = _subframe(a, depth + (assignment == 9)) + _subframe(b, depth + (assignment != 9))
            data = _prefix(count, count, 2, depth) + _frame(0, count, assignment, payload)
            yield f'stereo assignment {assignment} depth {depth}', data, _pcm(left, right, depth)

    for code, extra in [(12, b'\x30'), (13, b'\xbb\x80'), (14, b'\x12\xc0')]:
        data = _prefix(256, 256) + _frame(0, 256, 0, _subframe([-123], 16, 'constant'),
                                          size_code=8, rate_code=code, rate_bytes=extra)
        yield f'explicit sample rate {code}', data, _pcm([-123]*256)
    data = _prefix(384, 192, minimum=64)
    samples = []
    for size in (128, 64, 192):
        data += _frame(len(samples), size, 0, _subframe([size], 16, 'constant'), variable=True)
        samples.extend([size]*size)
    yield 'variable blocking and UTF-8 sample numbers', data, _pcm(samples)
    yield 'UTF-8 frame index and short tail', silent_flac(48000, 129*4096+3), bytes((129*4096+3)*4)
    yield '96 kHz silence', silent_flac(96000, 20001), bytes(10001*4)
    for rate in (48000, 44100):
        yield f'cross-frame {rate}', *_multiframe(rate)

    header = _prefix(count, count)
    frame = _frame(0, count, 0, _subframe(values, 16, 1, params=(6,)))
    yield 'truncated STREAMINFO', header[:-2], None
    yield 'missing frames', header, None
    yield 'short final payload', header + frame[:-6], None
    yield 'truncated footer', header + frame[:-1], None
    yield 'bad frame CRC16', header + frame[:-1] + bytes([frame[-1] ^ 1]), None
    # Recalculate the frame checksum so the header CRC8 is checked independently.
    bad = frame[:6] + bytes([frame[6] ^ 1]) + frame[7:-2]
    yield 'bad header CRC8 only', header + bad + _crc(bad, 16).to_bytes(2, 'big'), None
    yield 'reserved subframe type', header + _frame(0, count, 0, '00000100'), None
    yield 'missing last frame', _prefix(2*count, count) + frame, None
    yield 'unknown duration', _prefix(0, count) + frame, None
    yield 'duration beyond control protocol', _prefix(1 << 32, count) + frame, None
    yield 'unsupported channels', _prefix(count, count, channels=3) + frame, None
    yield 'mismatched block number', header + _frame(1, count, 0, _subframe(values, 16)), None
    yield 'reserved sample rate', header + _frame(0, count, 0, _subframe(values, 16), rate_code=15), None
    yield 'nonzero alignment', header + _frame(0, count, 0, _subframe([2], 16, 'constant', wasted=1) + '1'), None
    yield 'truncated seek point', header[:4] + b'\0' + header[5:] + b'\x83\0\0\x01\0' + frame, None


def _compare(name, command, source, expected):
    result = subprocess.run(command, input=source, capture_output=True, timeout=10)
    if result.returncode != int(expected is None):
        raise SystemExit(f'FAIL FLAC {name}: exit {result.returncode}, {len(result.stdout)} bytes, {result.stderr!r}')
    if expected is not None and result.stdout != expected:
        offset = next((i for i, (a, b) in enumerate(zip(result.stdout, expected)) if a != b),
                      min(len(result.stdout), len(expected)))
        raise SystemExit(f'FAIL FLAC {name}: first difference at byte {offset}, '
                         f'got {len(result.stdout)}, expected {len(expected)} bytes')


def check_file_batches(binary, path):
    # Multiple fixed-block batches with distinct column data, a short
    # final frame and CRC failures on either side of a tentative split.
    n = 4096
    count = 84*n+137
    prefix = _prefix(count, n, channels=2)
    blocks = []
    expected = bytearray()
    for i in range(85):
        size = min(count-i*n, n)
        left, right = i*101-4200, 7000-i*173
        data = b'\x02'+struct.pack('>h', left)*size + b'\x02'+struct.pack('>h', right)*size
        blocks.append(_frame(i,size,1,data,size_code=12 if size == n else None))
        expected.extend(struct.pack('<hh', left, right)*size)

    def compare(name, data, ok, pcm):
        path.write_bytes(data)
        output = subprocess.run([str(binary),'--file',str(path)], capture_output=True,timeout=15)
        if output.returncode != int(not ok) or output.stdout != pcm:
            raise SystemExit(f'FAIL FLAC batch {name} status={output.returncode} '
                             f'got={len(output.stdout)} expected={len(pcm)}')

    compare('valid', prefix+b''.join(blocks), True, expected)
    for i in (0, 13, 31, 54, 60, 77, 84):
        bad = list(blocks)
        bad[i] = bad[i][:-1]+bytes([bad[i][-1]^1])
        compare(f'bad CRC {i}', prefix+b''.join(bad), False, expected[:i*n//960*3840])
    compare('truncated',prefix+b''.join(blocks)[:-1],False,expected[:84*n//960*3840])

    # Insert a valid header in the final part of the right verbatim plane
    # just before a real boundary. A scan alone cannot certify a split.
    bad = list(blocks)
    frame = bytearray(bad[15][:-2])
    frame[-64:-58] = blocks[16][:6]
    bad[15] = frame+_crc(frame,16).to_bytes(2,'big')
    for j in range(3):
        word = frame[len(frame)-64+2*j:len(frame)-62+2*j]
        at = (16*n-32+j)*4+2
        expected[at:at+2] = word[::-1]
    compare('embedded valid header',prefix+b''.join(bad),True,expected)
    print(f'10 FLAC file batch and recovery cases passed: {binary.name}')


    # FLAC and the resampler have unrelated boundaries. Compare parallel
    # file mode to ordinary stdin, which uses the same FIR as the absolute
    # convolution tests. On failure the last packet also needs 32 future
    # source frames, even when the error is in the following FLAC frame.
    for rate in (32000,44100,88200,96000):
        label = f'{rate}Hz FIR'
        prefix = _prefix(count,n,channels=2,rate=rate)
        data = prefix+b''.join(blocks)
        serial = subprocess.check_output([str(binary)],input=data,timeout=15)
        assert len(serial) == (count*48000+rate-1)//rate*4
        compare(label,data,True,serial)
        if rate == 44100:
            for i in (1,9,42,76,84):
                bad = list(blocks)
                bad[i] = bad[i][:-1]+bytes([bad[i][-1]^1])
                full = (i*n-32)//882
                compare(f'{label} CRC {i}',prefix+b''.join(bad),False,serial[:full*3840])
            compare(f'{label} short',data[:-2],False,serial[:(84*n-32)//882*3840])
    print(f'10 FLAC resampling and recovery cases passed: {binary.name}')


def check_open_pipe(binary):
    # The writer deliberately stays open. A complete FLAC stream must
    # finish at the declared sample count without waiting for a pipe EOF.
    if not sys.platform.startswith('linux') or not Path('/dev/stdin').exists():
        return
    import os
    import select
    import time

    for rate in (44100, 48000):
        data = silent_flac(rate, rate*3)
        with subprocess.Popen([binary, '--file', '/dev/stdin'], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as proc:
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
                deadline = time.monotonic()+10
                pcm = bytearray()
                while True:
                    if not select.select([proc.stdout], [], [], max(0, deadline-time.monotonic()))[0]:
                        raise AssertionError(f'FLAC {rate} blocked after {len(pcm)} bytes')
                    block = os.read(proc.stdout.fileno(), 65536)
                    if not block:
                        break
                    pcm.extend(block)
                    assert len(pcm) <= 576000
                assert proc.wait(timeout=2) == 0
                assert pcm == bytes(576000)
            finally:
                if proc.poll() is None:
                    proc.kill()
    print('2 nonseekable FLAC files finished before input EOF')


def check_flac(binary):
    check_open_pipe(binary)
    from check import status
    assert _crc(b'123456789', 8) == 0xf4 and _crc(b'123456789', 16) == 0xfee8
    binary = Path(binary).resolve()
    for total, (name, data, expected) in enumerate(cases(), 1):
        _compare(name, [str(binary)], data, expected)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / '测试 track.flac'
        check_file_batches(binary,path)
        for rate in (48000, 44100):
            data, pcm = _multiframe(rate)
            path.write_bytes(data)
            block = rate // 50
            commands = bytearray()
            expected = bytearray(status(0, 8299, rate))
            # Seek forward, backward and into a short last packet. The 44.1 kHz
            # oracle includes the FIR's preceding history and future lookahead.
            for multiple in (5, 1, 0, 8 if rate == 48000 else 9):
                begin = multiple * block
                end = min(8299, begin + block)
                commands.extend(b'j' + struct.pack('<I', begin) + b'.')
                expected.extend(status(begin, 8299, rate))
                expected.extend(status(end, 8299, rate, pcm[multiple*3840:(multiple+1)*3840]))
            _compare(f'seek {rate}', [str(binary), '--control', str(path)], commands, expected)
        # A seek table must point to the first byte of a frame, relative to
        # the first audio frame. A damaged, skipped frame must not be decoded.
        prefix = _prefix(3072, 1024)
        frames = [_frame(i, 1024, 0, _subframe([i+1], 16, 'constant')) for i in range(3)]
        first = frames[0][:-1] + bytes([frames[0][-1] ^ 1])
        offset = len(first) + len(frames[1])
        for delta in (0, 1):
            table = struct.pack('>QQH', 2048, offset+delta, 1024) + bytes([255])*8 + bytes(10)
            path.write_bytes(prefix[:4] + b'\0' + prefix[5:] + b'\x83\0\0\x24' + table
                             + first + frames[1] + frames[2])
            expected = (status(0, 3072, 48000) + status(2048, 3072, 48000)
                        + status(3008, 3072, 48000, struct.pack('<hh', 3, 3)*960))
            _compare(f'seek table offset +{delta}', [str(binary), '--control', str(path)],
                     b'j' + struct.pack('<I', 2048) + b'.q', None if delta else expected)
    print(f'{total} FLAC stream and 4 FLAC seek cases passed: {binary.name}')


if __name__ == '__main__':
    check_flac(sys.argv[1])
