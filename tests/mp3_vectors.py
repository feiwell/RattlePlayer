"""Synthetic MPEG-1 Layer III framing, malformed side info and bounded file reads."""
from pathlib import Path
import struct
import subprocess
import tempfile


def silent_frame(mode=0, side=b'', data=b'', *, rate=48000, kbps=128):
    # By default 128 kb/s, 48 kHz, 384 bytes. Empty granules synthesize silence.
    overhead = 17 if mode >> 6 == 3 else 32
    index = {32: 1, 128: 9}[kbps] << 4 | (44100, 48000, 32000).index(rate) << 2
    frame = bytes([255, 251, index, mode]) + side.ljust(overhead, b'\0') + data
    return frame.ljust(144000*kbps//rate, b'\0')


def silent_mp3(count=50):
    return silent_frame() * count


def fixtures():
    silent = silent_frame()
    for mode in (0, 0x40, 0x60, 0x80, 0xc0):
        yield f'silent mode {mode}', silent_frame(mode) * 2, 2304
    for ver in (2, 3, 4):
        tag = b'ID3' + bytes([ver, 0, 0, 0, 0, 0, 3]) + b'abc'
        yield f'ID3v2.{ver} and v1', tag + silent + b'TAG' + bytes(125), 1152
    yield 'ID3v2.4 footer', b'ID3\4\0\x10' + bytes(4) + b'3DI\4\0\x10' + bytes(4) + silent, 1152
    for sig in (b'Xing', b'Info'):
        for codec in (b'LAME', b'Lavc', b'Lavf'):
            delay, padding = 576, 1024
            tag = sig + struct.pack('>I', 15) + bytes(112) + codec + bytes(17)
            tag += (delay << 12 | padding).to_bytes(3, 'big')
            yield f'{sig}/{codec}', silent_frame(data=tag) + silent * 4, 4608 - delay - padding
    yield 'frame crossing 64 KiB cache boundary', silent * 179, 179 * 1152
    yield 'reservoir back beyond start', silent_frame(side=b'\x01'), None
    yield 'reserved bit rate', b'\xff\xfb\xf4' + silent[3:], None
    yield 'free format', b'\xff\xfb\x04' + silent[3:], None
    yield 'incorrect CRC', b'\xff\xfa' + silent[2:], None
    protected = b'\xff\xfa\x94\x00\x70\x5a' + bytes(378)
    yield 'alternating CRC presence', protected + silent + protected, 3456
    yield 'bad side information CRC after valid frame', silent + protected[:8] + b'\x01' + protected[9:], None
    yield 'unsupported intensity', silent_frame(0x50), None
    yield 'reserved sample rate', b'\xff\xfb\x9c' + silent[3:], None
    yield 'mixed channel counts', silent + silent_frame(0xc0), None
    yield 'truncated second frame', silent + silent[:-1], None
    yield 'ID3 missing audio', b'ID3\3' + bytes(6), None
    yield 'invalid syncsafe', b'ID3\3\0\0\x80\0\0\0' + silent, None
    yield 'carrier only', silent_frame(data=b'Xing'), None
    # Granule zero begins after 9 reservoir, 3 private and 8 SCFSI bits.
    for name, start, width, value in [('part overflow', 0, 12, 4095), ('too many pairs', 12, 9, 289),
                                      ('bad block switch', 33, 1, 1), ('forbidden book', 34, 5, 14),
                                      ('region count', 49, 7, 127), ('missing scales', 29, 4, 15)]:
        side = (value << (256 - 20 - start - width)).to_bytes(32, 'big')
        yield name, silent_frame(side=side), None


def _coded_stream(rate, channels, kbps, samples, delay, fault):
    # One signed nonzero coefficient per granule and channel. Book 1 encodes
    # (1, 0) as 01 followed by the sign. Vary gain and sign across frames so
    # dropped/reordered packets and stale synthesis overlap change the PCM.
    count = (samples+delay+529+1151)//1152
    padding = count*1152-samples-delay
    tag = b'Xing'+bytes(4)+b'LAME'+bytes(17)+(delay << 12 | padding).to_bytes(3, 'big')
    mode = 0xc0 if channels == 1 else 0
    side = 17 if channels == 1 else 32
    template = silent_frame(mode, rate=rate, kbps=kbps)
    stride = len(template)
    slot = stride-4-side
    stream = bytearray(silent_frame(mode, data=tag, rate=rate, kbps=kbps) + template*count)
    broken = None
    for i in range(count):
        # Main data fills earlier payload slots first. At 32 kb/s stereo the
        # 511-byte reservoir reaches back across nine 60-byte payloads.
        back = min(511, i*(slot-channels))
        info = back << (9 if channels == 1 else 11)  # private bits and SCFSI
        codes = 0
        word = (i+1)*0x9e3779b1
        for _ in range(2*channels):
            gain = 184 + (word >> 1 & 15)
            # 59-bit granule info. part2_3_length=3, big_values=1, long block,
            # scalefac_compress=0 and table_select[0]=1.
            info = info << 59 | 3 << 47 | 1 << 38 | gain << 30 | 1 << 20
            codes = codes << 3 | 2 | (word & 1)
            word >>= 5
        at = (i+1)*stride+4
        stream[at:at+side] = info.to_bytes(side, 'big')
        owner, pos = divmod(i*slot-back, slot)
        if pos+channels > slot:
            raise ValueError('Synthetic main data crosses a payload boundary')
        at = (owner+1)*stride+4+side+pos
        stream[at:at+channels] = (codes << (2*channels)).to_bytes(channels, 'big')
        if i == fault:
            broken = at
    return stream, broken


def check_file_batches(binary, path):
    # Cover the two-second threshold, final packets shorter than the FIR
    # look-ahead and a second group of workers after 19.22 seconds.
    cases = [
        # Hz, channels, kb/s, source samples after gapless trim, delay, bad frame
        (48000, 1, 128, 2*48000-1, 0, None),
        (48000, 1, 128, 2*48000, 0, None),
        (48000, 2, 32, 4*48000+7, 576, 85),
        (32000, 1, 128, 4*32000+13, 608, 61),
        (44100, 2, 128, 30*44100+1, 1728, 812),
    ]
    for rate, channels, kbps, samples, delay, fault in cases:
        stream, broken = _coded_stream(rate, channels, kbps, samples, delay, fault)
        label = f'MP3 {rate} Hz {channels}ch {samples} samples'
        serial = subprocess.run([binary], input=stream, capture_output=True, timeout=15)
        pcm = serial.stdout
        length = (samples*48000+rate-1)//rate*4
        if serial.returncode or len(pcm) != length or not any(pcm):
            raise SystemExit(f'{label}: bad serial reference status={serial.returncode} bytes={len(pcm)}')
        words = memoryview(pcm).cast('h')
        if (words[::2] == words[1::2]) != (channels == 1):
            raise SystemExit(f'{label}: unexpected channel duplication')

        def compare(status, expected):
            path.write_bytes(stream)
            result = subprocess.run([binary, '--file', path], input=b'', capture_output=True, timeout=15)
            if result.returncode != status or result.stdout != expected:
                raise SystemExit(f'{label}: file status={result.returncode} bytes={len(result.stdout)}, '
                                 f'expected status={status} bytes={len(expected)}')

        compare(0, pcm)
        if fault is None:
            continue
        # Change only main data. Code 000 needs two signs beyond the three
        # allotted bits, so the frame index remains valid but decoding fails.
        stream[broken] ^= 0x40
        failed = subprocess.run([binary], input=stream, capture_output=True, timeout=15)
        # A complete resampled packet needs another 32 real input samples.
        # Both FIR faults fall in that look-ahead, just past a packet boundary.
        good = fault*1152-delay-529
        packets = (good-(32 if rate != 48000 else 0))//(rate//50)
        if failed.returncode != 1 or failed.stdout != pcm[:packets*960*4]:
            raise SystemExit(f'{label}: incorrect serial failure prefix for frame {fault}')
        compare(failed.returncode, failed.stdout)
    print(f'MP3 file batches: {len(cases)} exact nonzero streams, 3 damaged prefixes passed: {binary.name}')


def check_mp3(binary):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / '静音 sample.mp3'
        for total, (name, data, frames) in enumerate(fixtures(), 1):
            path.write_bytes(data)
            for args, source in (([binary], data), ([binary, '--file', path], b'')):
                run = subprocess.run(args, input=source, capture_output=True, timeout=10)
                if run.returncode != int(frames is None) or (frames is not None and run.stdout != bytes(frames*4)):
                    raise SystemExit(f'MP3 {name} ({len(args)} args): exit={run.returncode}, '
                                     f'bytes={len(run.stdout)}, stderr={run.stderr[:300]!r}')
        check_file_batches(binary, path)
    print(f'{total} MP3 framing cases passed on stdin and --file: {binary.name}')
