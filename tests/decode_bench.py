"""Linux/WSL 同机解码基准，仅用于可信样片。

python3 tests/decode_bench.py --core ./player --baseline ./old --ffmpeg ffmpeg a.mp4 b.mkv
python3 tests/decode_bench.py --core ./player --frames 12 --rounds 5 short.mp4

每片按显示顺序取前 N 帧，短片取全部。各方法在计时前后独立比较原生 Y/U/V
串联 SHA-256，计时轮换起跑顺序。计时含启动、解封装、解码、全部管道读写及
退出，不含探测和散列。核心逐帧请求，FFmpeg 连续输出，测得的是端到端吞吐。
"""

import argparse
from contextlib import contextmanager
import hashlib
import signal
from statistics import median
import struct
import subprocess
import sys
from time import perf_counter


HEADER = struct.Struct('<4s6I2Q')
CODECS = {5: 'AVC', 6: 'HEVC', 7: 'HEVC'}


class CorePath(argparse.Action):
    """A verified wrapper argument must not be overridden by later flags."""
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error('specify --core only once')
        setattr(namespace, self.dest, values)


@contextmanager
def process(cmd, timeout):
    """Bound even a blocked pipe read or wait for EOF on Linux."""
    def expired(signum, frame):
        raise TimeoutError(f'timeout after {timeout}s')

    previous = signal.signal(signal.SIGALRM, expired)
    try:
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            signal.setitimer(signal.ITIMER_REAL, timeout)
            try:
                yield child
                if child.stdout.read(1):
                    raise ValueError('unexpected trailing output')
                if child.wait():
                    raise ValueError(f'exit code {child.returncode}')
            except BaseException:
                child.kill()
                raise
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
    finally:
        signal.signal(signal.SIGALRM, previous)


def probe(binary, path, timeout):
    with process([binary, '--probe', path], timeout) as child:
        child.stdin.close()
        raw = child.stdout.read(HEADER.size)
        if len(raw) != HEADER.size:
            raise ValueError('short probe')
        magic, w, h, codec, _, _, count, _, _ = HEADER.unpack(raw)
        if (magic not in (b'RPV1', b'RPV2', b'RPV3') or codec not in CODECS
                or not 0 < w <= 4096 or not 0 < h <= 2160 or w % 2 or h % 2
                or not 0 < count <= 500000):
            raise ValueError(f'unsupported probe {raw!r}')
        return w, h, codec, count


def child_cpu():
    # Benchmarks launch one child at a time and always reap it before the
    # second reading. Include all decoder threads, exclude the Python reader.
    from resource import RUSAGE_CHILDREN, getrusage
    usage = getrusage(RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def metrics_text(timings):
    if not timings:
        return ''
    first, cpu = zip(*timings)
    return f'first_ms={median(first)*1000:.3f} cpu_ms={median(cpu)*1000:.3f} '


def decode(cmd, requests, count, size, timeout, digest=None, *, look_ahead=False, timings=None):
    # BufferedReader.read fills each request unless the pipe reaches EOF.
    buffer = bytearray(size)
    if timings is not None:
        cpu = child_cpu()
    start = perf_counter()
    with process(cmd, timeout) as child:
        if not requests:
            child.stdin.close()
        for index in range(count):
            if requests:
                command = index | (1 << 30) if look_ahead else index
                child.stdin.write(struct.pack('<I', command))
                child.stdin.flush()
                header = child.stdout.read(8)
                if header != struct.pack('<II', command, size):
                    raise ValueError(f'frame {index} expected {size} bytes, header={header.hex()}')
            received = child.stdout.readinto(buffer)
            if received != size:
                raise ValueError(f'short frame {index}, received {received}/{size} bytes')
            if timings is not None and index == 0:
                first = perf_counter()-start
            if digest is not None:
                digest.update(buffer)
        if requests:
            child.stdin.write(struct.pack('<I', 0xffffffff))
            child.stdin.close()
    elapsed = perf_counter()-start
    if timings is not None:
        timings.append((first, child_cpu()-cpu))
    return count / elapsed


def benchmark(args, path):
    info = probe(args.core, path, args.timeout)
    w, h, codec, total = info
    count = min(args.frames, total)
    fmt = 'yuv420p10le' if codec == 7 else 'yuv420p'
    size = w*h*3 if codec == 7 else w*h*3//2
    methods = [('core', [args.core, '--frames', path], True)]
    if args.look_ahead:
        methods.append(('core-ahead', [args.core, '--frames', path], True))
    if args.baseline:
        if probe(args.baseline, path, args.timeout) != info:
            raise ValueError('baseline probe differs from core')
        methods.append(('baseline', [args.baseline, '--frames', path], True))
    if args.ffmpeg:
        for label, threads in [('ffmpeg-1', '1'), ('ffmpeg-auto', '0')]:
            cmd = [args.ffmpeg, '-nostdin', '-v', 'error', '-hwaccel', 'none',
                   '-threads', threads, '-i', path, '-map', '0:v:0', '-an', '-sn', '-dn',
                   '-fps_mode', 'passthrough']
            if path.lower().endswith('.mkv'):
                cmd += ['-enc_time_base', 'demux']
            cmd += ['-frames:v', str(count), '-pix_fmt', fmt, '-c:v', 'rawvideo',
                    '-threads:v', '1', '-f', 'rawvideo', 'pipe:1']
            methods.append((label, cmd, False))

    expected = None
    rates = {label: [] for label, _, _ in methods}
    timings = {label: [] if args.metrics else None for label in rates}
    for round_id in range(-1, args.rounds+1):
        offset = max(0, round_id) % len(methods)
        for label, cmd, requests in methods[offset:] + methods[:offset]:
            digest = hashlib.sha256() if round_id in (-1, args.rounds) else None
            try:
                rate = decode(cmd, requests, count, size, args.timeout, digest,
                              look_ahead=label == 'core-ahead',
                              timings=timings[label] if digest is None else None)
            except (OSError, ValueError) as error:
                raise ValueError(f'{label} round {round_id+1} {error}') from error
            if digest is None:
                rates[label].append(rate)
            elif expected is None:
                expected = digest.hexdigest()
            elif digest.hexdigest() != expected:
                raise ValueError(f'SHA-256 mismatch core={expected} {label}={digest.hexdigest()}')

    for label, values in rates.items():
        rounds = ','.join(f'{rate:.3f}' for rate in values)
        print(f'{path!r} {CODECS[codec]} {w}x{h} {fmt} method={label} frames={count} '
              f'sha256={expected} {metrics_text(timings[label])}'
              f'median_fps={median(values):.3f} rounds_fps=[{rounds}]', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--core', required=True, metavar='BIN', action=CorePath)
    parser.add_argument('--baseline', metavar='OLD_BIN')
    parser.add_argument('--metrics', action='store_true', help='同时记录首幅完整画面和解码进程 CPU 时间')
    parser.add_argument('--look-ahead', action='store_true', help='同时测试当前核心传输时预解下一帧')
    parser.add_argument('--ffmpeg', help='同时测单线程和自动线程数的软件解码')
    parser.add_argument('--frames', type=int, default=144, help='每片最多帧数（默认 144）')
    parser.add_argument('--rounds', type=int, default=3, help='计时轮数（默认 3）')
    parser.add_argument('--timeout', type=int, default=120, help='每个子进程的超时秒数（默认 120）')
    parser.add_argument('files', nargs='+', metavar='FILE')
    args = parser.parse_args()
    if min(args.frames, args.rounds, args.timeout) <= 0:
        parser.error('--frames, --rounds and --timeout must be positive')
    for path in args.files:
        try:
            benchmark(args, path)
        except (OSError, ValueError) as error:
            sys.exit(f'{path!r} {error}')


if __name__ == '__main__':
    main()
