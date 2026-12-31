"""HEVC short-term reference and presentation-order matrix (test-only x265).

    python -B tests/hevc_b_interop.py --encoder X265_FFMPEG --reference FFMPEG --probe-tool FFPROBE --generate-only --extra
    python -B tests/hevc_b_interop.py --reference FFMPEG --probe-tool FFPROBE --extra
    python -B tests/hevc_b_interop.py --reference FFMPEG --probe-tool FFPROBE --host PLAYER INPUT.mp4
"""
import argparse
from pathlib import Path
import struct
import sys

from hevc_interop import compare, video_probe
from profile_interop import ROOT, tool


OUT = ROOT/'build'/'h9-vectors'
FIXTURES = ROOT/'tests'/'fixtures'/'hevc-b'
BASE = ('pools=none:frame-threads=1:keyint=12:bframes=3:ref=3:wpp=0:b-adapt=0:'
        'b-pyramid=0:temporal-mvp=0:weightp=0:weightb=0:open-gop=0:sao=0:no-deblock=1:'
        'aq-mode=0:cutree=0:scenecut=0:qp=27:repeat-headers=0:info=0:log-level=error')
CASES = {
    'p-ref': 'bframes=0:ref=4',
    'b1': 'bframes=1:ref=1',
    'b3': '',
    'pyramid': 'b-pyramid=1',
    'default': None,
}
EXTRA = {
    'tmvp': 'temporal-mvp=1:b-pyramid=1',
    'wpp': 'pools=2:wpp=1:b-pyramid=1',
    'filter': 'deblock=0:sao=1:b-pyramid=1',
    'signed': 'b-pyramid=1',
    'many': 'ref=6:bframes=6:keyint=24:b-pyramid=1',
    'weight-p': 'bframes=0:weightp=1',
    'weight-b': 'weightp=1:weightb=1:b-pyramid=1',
    'open': 'open-gop=1:b-pyramid=1',
    'medium': 'pools=2:wpp=1:crf=26:b-pyramid=1:temporal-mvp=1:weightp=1:aq-mode=2:sao=1:deblock=0',
}


def pack(args, path, stem):
    stream, packets = video_probe(args.probe_tool, path)
    data = path.read_bytes()
    i = data.index(b'hvcC')
    n = struct.unpack_from('>I', data, i-4)[0]-8
    hvcc = data[i+4:i+4+n]
    assert len(hvcc) == n and n > 22 and hvcc[0] == 1
    samples = b''.join(struct.pack('<I', size)+data[pos:pos+size] for _, pos, size in packets)
    yuv = tool(args.reference, '-i', path, '-an', '-pix_fmt', 'yuv420p', '-f', 'rawvideo', 'pipe:1')
    assert len(yuv) == stream['width']*stream['height']*3//2*len(packets)
    order = [pts for pts, _, _ in packets]
    assert len(set(order)) == len(order)
    # Compact display index for every compressed packet in decode order.
    mapping = {pts: i for i, pts in enumerate(sorted(order))}
    permutation = [mapping[pts] for pts in order]
    for ext, raw in [('.yuv', yuv), ('.hvcc', hvcc), ('.packets', samples),
                     ('.order', struct.pack(f'<{len(order)}I', *permutation))]:
        target = OUT / (stem+ext)
        if target.exists():
            assert target.read_bytes() == raw, f'outdated development vector: {target}'
        else:
            target.write_bytes(raw)
    print(path.name, len(packets), 'pictures; POC order:', permutation[:24], flush=True)


def generate(args, name, options):
    path = OUT / (name+'.mp4')
    if not path.exists():
        params = BASE
        if options is None:
            params = 'pools=none:frame-threads=1:info=0:log-level=error'
        elif options:
            if 'crf=' in options:
                params = params.replace(':qp=27', '')
            if 'deblock=' in options:
                params = params.replace(':no-deblock=1', '')
            params += ':' + options
        dimensions = '320x192' if name in ('wpp', 'medium') else '192x128'
        src = f'testsrc2=size={dimensions}:rate=24:duration=1'
        if name.startswith('weight-'):
            src += ',fade=in:s=0:n=24'
        flags = ['-movflags', '+negative_cts_offsets'] if name == 'signed' else []
        tool(args.encoder, '-n', '-f', 'lavfi', '-i', src, '-pix_fmt', 'yuv420p',
             '-c:v', 'libx265', '-preset', 'medium', '-x265-params', params, '-tag:v', 'hvc1', *flags, path)
    pack(args, path, name)


def demo(args):
    # The original uncompressed picture and PCM inputs are optional on this
    # development machine. Default regression uses the fixed files instead.
    folder = ROOT/'build'/'codec'
    dest = OUT/'Twilight-B.mp4'
    if not dest.exists():
        params = ('pools=2:frame-threads=1:keyint=24:scenecut=0:open-gop=0:bframes=4:'
                  'b-adapt=0:b-pyramid=1:ref=3:wpp=1:info=0:log-level=error')
        tool(args.encoder, '-n', '-f', 'rawvideo', '-pix_fmt', 'yuv420p', '-s', '480x270',
             '-r', '24', '-i', folder/'demo.yuv', '-i', folder/'demo.wav', '-c:v', 'libx265',
             '-preset', 'medium', '-tag:v', 'hvc1', '-x265-params', params, '-c:a', 'aac',
             '-b:a', '128k', '-aac_pns', '0', '-ar', '48000', '-ac', '1', dest)
    remux = dest.with_suffix('.mkv')
    if not remux.exists():
        tool(args.reference, '-n', '-i', dest, '-map', '0:v', '-map', '0:a', '-c', 'copy', remux)
    pack(args, dest, 'Twilight-B')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('movies', type=Path, nargs='*')
    parser.add_argument('--reference', type=Path, required=True)
    parser.add_argument('--probe-tool', type=Path, required=True)
    parser.add_argument('--encoder', type=Path)
    parser.add_argument('--generate-only', action='store_true')
    parser.add_argument('--extra', action='store_true')
    parser.add_argument('--demo', action='store_true', help='also encode build/codec/demo.yuv and demo.wav into build/h9-vectors')
    parser.add_argument('--host', type=Path)
    args = parser.parse_args()
    cases = {**CASES, **(EXTRA if args.extra else {})}
    if args.host:
        args.host = args.host.resolve()
    if (args.generate_only or args.demo) and not args.encoder:
        parser.error('--generate-only and --demo require --encoder')
    if args.encoder:
        OUT.mkdir(exist_ok=True, parents=True)
        for name, options in cases.items():
            generate(args, name, options)
        if args.demo:
            demo(args)
        if args.generate_only:
            return
    demos = OUT if args.demo else FIXTURES
    paths = args.movies or ([OUT/(name+'.mp4') for name in cases] +
                           [demos/('Twilight-B.'+ext) for ext in ('mp4', 'mkv')])
    errors = []
    for path in paths:
        try:
            compare(path, args)
        except (AssertionError, OSError, ValueError, struct.error) as error:
            errors.append(path.name)
            print(f'FAIL {path.name}: {error}', file=sys.stderr, flush=True)
    if errors:
        raise SystemExit('Rejected or different: '+', '.join(errors))


if __name__ == '__main__':
    main()
