"""Optional synthetic AVC matrix. External tools only encode and supply test oracles.

    python tests/profile_interop.py --generate-only --encoder ENCODER --reference FFMPEG
    python tests/profile_interop.py --host PLAYER build/profile/main-b.mp4
    python tests/profile_interop.py --extra --probe-tool FFPROBE
    python tests/profile_interop.py --slices --generate --encoder ENCODER --reference FFMPEG

Without --host, run the current WSL Rattle binary via the desktop's launcher.
The optional FFprobe check compares presentation timestamps and sample ranges;
it is not needed if the fixed-rate fixtures and their .yuv/.s16 files exist.
"""
import argparse
from array import array
import json
from pathlib import Path
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'build' / 'profile'
BASE = ('threads=1:scenecut=0:keyint=12:weightp=0:weightb=0:b-pyramid=none:'
        'direct=spatial:ref=1:bframes=0:cabac=1:8x8dct=0')
B = 'ref=3:bframes=2:b-adapt=0'
CASES = {
    'baseline': 'cabac=0',
    'main-i': 'keyint=1',
    'main-p': 'ref=1',
    'main-ref': 'ref=3',
    'main-b': B,
    'high-p': '8x8dct=1',
    'high-b': '8x8dct=1:' + B,
    'cavlc-b': 'cabac=0:' + B,
}
EXTRA = {
    'high-i': '8x8dct=1:keyint=1',
    'high-ref': '8x8dct=1:ref=3',
    'high-cavlc': '8x8dct=1:cabac=0:' + B,
    'main-b1': 'ref=1:bframes=1:b-adapt=0',
    'main-temporal': B + ':direct=temporal',
    'main-weight': B + ':weightp=2:weightb=1',
    'main-signed': B,  # Signed ctts offsets instead of the normal initial edit.
    'high-pyramid': '8x8dct=1:' + B + ':b-pyramid=normal',
    'high-default': None,  # Let the medium preset choose modes and references.
}
SLICES = {
    'baseline-rows': 'cabac=0:slices=3',
    'main-rows': B + ':slices=2',
    'high-cavlc-mbs': '8x8dct=1:cabac=0:' + B + ':slice-max-mbs=13',
    'high-cabac-mbs': '8x8dct=1:' + B + ':slice-max-mbs=7:weightp=2:weightb=1',
    'high-threads': '8x8dct=1:' + B + ':sliced-threads=1:threads=2:slices=2',
    'baseline-mbs': 'cabac=0:slice-max-mbs=1:no-deblock=1',
}
HEADER = struct.Struct('<4sIIIIIIQQ')
ENTRY = struct.Struct('<QQI')
STATUS = struct.Struct('<IIIHBB')


def tool(exe, *args):
    return subprocess.run([exe, '-v', 'error', *args], stdin=subprocess.DEVNULL,
                          capture_output=True, check=True, timeout=60).stdout


def generate(name, params, args):
    output = args.folder / (name + '.mp4')
    profile = 'high' if name.startswith('high') else 'baseline' if name.startswith('baseline') else 'main'
    if not output.exists() or args.replace:
        preset = 'medium' if params is None else 'veryfast'
        settings = 'threads=1:keyint=12:scenecut=0' if params is None else BASE + ':' + params
        flags = ['-movflags', '+negative_cts_offsets'] if name == 'main-signed' else []
        tool(args.encoder, '-y', '-f', 'lavfi', '-i', 'testsrc2=size=160x96:rate=24:duration=1',
             '-f', 'lavfi', '-i', 'sine=frequency=431:duration=1:sample_rate=48000',
             '-pix_fmt', 'yuv420p', '-c:v', 'libx264', '-profile:v', profile, '-preset', preset,
             '-x264-params', settings, '-c:a', 'aac', '-b:a', '128k', '-aac_pns', '0',
             '-ar', '48000', '-ac', '2', *flags, output)
    for suffix, options in [('.yuv', ('-an', '-pix_fmt', 'yuv420p', '-f', 'rawvideo')),
                            ('.s16', ('-vn', '-f', 's16le'))]:
        dest = output.with_suffix(suffix)
        if not dest.exists() or args.replace:
            tool(args.reference, '-y', '-i', output, *options, dest)
    if output.with_suffix('.yuv').stat().st_size != 160*96*3//2*24:
        raise ValueError('expected 24 reference pictures')
    if output.with_suffix('.s16').stat().st_size < 48000*4:
        raise ValueError('not enough reference audio')
    print(f'{name}: {output.stat().st_size} bytes, reference frames and PCM ready', flush=True)


def invoke(path, mode, payload, host):
    if host:
        cmd = [host, '--'+mode, path]
    else:
        sys.path.insert(0, str(ROOT))
        from desktop.transport import _command, _linux_path
        cmd = _command(mode, _linux_path(path))
    return subprocess.run(cmd, cwd=ROOT, input=payload, capture_output=True, timeout=90)


def pictures(path, host, w, h, n, reference):
    size = w*h*3//2
    if len(reference) != size*n:
        raise ValueError(f'wrong reference size: {len(reference)}, expected {size*n}')
    seeks = [n-1, 0, n//2, n//2-1, n//2+1, 1, 1, n-2, n//3, n-1]
    order = list(range(n)) + [i for i in seeks if 0 <= i < n]
    run = invoke(path, 'frames', struct.pack(f'<{len(order)}I', *order), host)
    pos = 0
    for step, idx in enumerate(order):
        tag = f'display frame {idx} (request {step})'
        if pos+8+size > len(run.stdout):
            raise AssertionError(f'{tag}: incomplete output, exit {run.returncode}, {run.stderr[-160:]!r}')
        header = struct.unpack_from('<II', run.stdout, pos)
        if header != (idx, size):
            raise AssertionError(f'{tag}: reply header {header}')
        pos += 8
        expected = reference[idx*size:(idx+1)*size]
        actual = run.stdout[pos:pos+size]
        pos += size
        if actual != expected:
            offset = next(j for j, (x, y) in enumerate(zip(actual, expected)) if x != y)
            delta = [abs(x-y) for x, y in zip(actual, expected) if x != y]
            area = w*h
            if offset < area:
                plane, row, col = 'Y', offset//w, offset%w
            else:
                channel, local = divmod(offset-area, area//4)
                plane, row, col = 'UV'[channel], local//(w//2), local%(w//2)
            other = next((j for j in range(n) if actual == reference[j*size:(j+1)*size]), None)
            raise AssertionError(f'{tag}: first mismatch {plane} x={col},y={row}, '
                                 f'got {actual[offset]}, expected {expected[offset]}; '
                                 f'{len(delta)} differences, max {max(delta)}, matches frame {other}')
    if run.returncode or pos != len(run.stdout):
        raise AssertionError(f'unexpected exit {run.returncode} or extra bytes {len(run.stdout)-pos}')
    return len(order) - n


def compare(path, args):
    path = path.resolve()
    probe = invoke(path, 'probe', b'', args.host)
    if probe.returncode or len(probe.stdout) != HEADER.size:
        raise AssertionError(f'probe rejected, rc={probe.returncode}, {probe.stderr[-160:]!r}')
    magic, w, h, codec, rate, channels, n, scale, duration = HEADER.unpack(probe.stdout)
    if magic != b'RPV2' or codec != 5 or rate != 48000 or channels not in (1, 2) or not scale or not n:
        raise ValueError('expected H.264 + 48 kHz mono/stereo AAC-LC')
    samples = (duration*rate+scale-1)//scale
    if args.reference and not args.generate:
        yuv = tool(args.reference, '-i', path, '-an', '-pix_fmt', 'yuv420p', '-f', 'rawvideo', 'pipe:1')
        pcm = tool(args.reference, '-i', path, '-vn', '-f', 's16le', 'pipe:1')
    else:
        yuv = path.with_suffix('.yuv').read_bytes()
        pcm = path.with_suffix('.s16').read_bytes()
    seeks = pictures(path, args.host, w, h, n, yuv)
    run = invoke(path, 'video', b'.'*((samples+959)//960), args.host)
    if run.returncode or run.stdout[:HEADER.size] != probe.stdout:
        raise AssertionError(f'control stream rejected: {run.returncode}')
    offset = HEADER.size + n*ENTRY.size
    index = list(ENTRY.iter_unpack(run.stdout[HEADER.size:offset]))
    if args.probe_tool:
        streams = json.loads(tool(args.probe_tool, '-select_streams', 'v:0', '-show_packets',
                                  '-show_entries', 'packet=pts,pos,size:stream=time_base', '-of', 'json', path))
        num, den = map(int, streams['streams'][0]['time_base'].split('/'))
        packets = sorted((int(p['pts']), int(p['pos']), int(p['size'])) for p in streams['packets'])
        if len(packets) != n:
            raise AssertionError('wrong packet count')
        for i, ((pts, start, size), (ref, loc, length)) in enumerate(zip(index, packets)):
            if pts*den != ref*num*scale or (start, size) != (loc, length):
                raise AssertionError(f'presentation index {i}: {(pts,start,size)} vs {(ref,loc,length)}')
    elif any(pts*n != i*duration for i, (pts, _, _) in enumerate(index)):
        raise AssertionError('non-CFR timeline; provide --probe-tool for variable timestamps')
    data = bytearray()
    for start in range(-960, samples, 960):
        count = 0 if start < 0 else min(samples-start, 960)
        expected = (max(0, start)+count, samples, rate, count*4, 100, 0)
        reply = STATUS.unpack_from(run.stdout, offset)
        if reply != expected:
            raise AssertionError(f'control stream: got {reply}, expected {expected}')
        offset += STATUS.size
        data.extend(run.stdout[offset:offset+4*count])
        offset += 4*count
    if offset != len(run.stdout) or len(pcm) < 2*samples*channels:
        raise AssertionError('PCM length mismatch')
    ref = array('h', pcm)
    error = max(abs(a-ref[i*channels//2]) for i, a in enumerate(array('h', data)))
    if error > 1:
        raise AssertionError(f'AAC maximum S16 difference {error}, expected <= 1 for PNS-off fixtures')
    print(f'{path.name}: {n} exact frames, {seeks} seeks, {samples} audio pairs (max error {error})', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('movies', type=Path, nargs='*', help='specific MP4(s); default: basic matrix')
    parser.add_argument('--host', type=Path, help='player executable; default: desktop WSL launcher')
    parser.add_argument('--encoder', type=Path, help='trusted FFmpeg with libx264 and AAC')
    parser.add_argument('--reference', type=Path, help='trusted FFmpeg reference decoder')
    parser.add_argument('--probe-tool', type=Path, help='trusted FFprobe to check packet offsets and timestamps')
    parser.add_argument('--generate', action='store_true', help='create missing matrix fixtures before comparing')
    parser.add_argument('--generate-only', action='store_true', help='create fixtures without invoking Rattle')
    parser.add_argument('--replace', action='store_true', help='regenerate existing named synthetic fixtures')
    matrix = parser.add_mutually_exclusive_group()
    matrix.add_argument('--extra', action='store_true', help='also try weighted, temporal, B-pyramid, signed CTTS and medium')
    matrix.add_argument('--slices', action='store_true', help='run the multi-slice matrix in build/ms-vectors instead')
    args = parser.parse_args()
    args.folder = ROOT / 'build' / 'ms-vectors' if args.slices else OUTPUT
    cases = SLICES if args.slices else {**CASES, **(EXTRA if args.extra else {})}
    if args.host:
        args.host = args.host.resolve()
    if args.generate or args.generate_only:
        if not args.encoder or not args.reference or args.movies:
            parser.error('generation needs --encoder and --reference and no positional files')
        args.folder.mkdir(exist_ok=True, parents=True)
        for name, params in cases.items():
            generate(name, params, args)
        if args.generate_only:
            return
    failed = 0
    for path in args.movies or [args.folder/(name+'.mp4') for name in cases]:
        try:
            compare(path, args)
        except (AssertionError, ValueError, OSError, subprocess.SubprocessError, struct.error) as error:
            failed += 1
            print(f'FAIL {path.name}: {error}', file=sys.stderr, flush=True)
    if failed:
        raise SystemExit(f'{failed} profile comparisons failed')


if __name__ == '__main__':
    main()
