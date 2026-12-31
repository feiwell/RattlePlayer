"""Optional 10-bit HEVC matrix. x265 and independent FFmpeg are test tools only.

    python -B tests/hevc10_interop.py --encoder X265_FFMPEG --reference FFMPEG --probe-tool FFPROBE --generate-only --extra --demo
    python -B tests/hevc10_interop.py --reference FFMPEG --probe-tool FFPROBE --extra
"""
import argparse
from array import array
import json
from pathlib import Path
import struct
import subprocess
import sys

from profile_interop import ROOT, tool, invoke, HEADER, ENTRY, STATUS
from hevc10_stream import compare as compare_planes


OUT = ROOT/'build'/'ten-vectors'
FIXTURES = ROOT/'tests'/'fixtures'/'hevc10'
BASE = ('pools=none:frame-threads=1:keyint=12:bframes=3:ref=3:wpp=0:b-adapt=0:'
        'b-pyramid=1:temporal-mvp=0:weightp=0:weightb=0:open-gop=0:sao=0:no-deblock=1:'
        'aq-mode=0:cutree=0:scenecut=0:qp=27:repeat-headers=0:info=0:log-level=error')
CASES = {
    'i': 'keyint=1:bframes=0',
    'p': 'bframes=0:ref=1',
    'b': '',
    'default': None,
}
EXTRA = {
    'filter': 'deblock=1,1:sao=1:temporal-mvp=1',
    'sao': 'sao=1',
    'deblock': 'deblock=-2,-1',
    'ramp': 'qp=0:bframes=0:ref=1',
    'lowqp': 'qp=0:bframes=0:ref=1',
    'highqp': 'qp=47',
    'crop': 'sao=1:deblock=0:temporal-mvp=1',
    'tu': 'tu-intra-depth=3:tu-inter-depth=3:tskip=1:qp=12',
    'wpp': 'pools=2:wpp=1:crf=24:aq-mode=2:deblock=0:sao=1:temporal-mvp=1',
    'weight-p': 'bframes=0:weightp=1',
    'weight-b': 'weightp=1:weightb=1',
    'hev1': 'repeat-headers=1:ctu=32',
    'open': 'open-gop=1:temporal-mvp=1:deblock=0:sao=1',
}


def video_probe(probe, path):
    info = json.loads(tool(probe, '-select_streams', 'v:0', '-show_packets', '-show_entries',
                           'packet=pts,pos,size:stream=codec_name,pix_fmt,width,height,time_base',
                           '-of', 'json', path))
    stream, = info['streams']
    assert stream['codec_name'] == 'hevc' and stream['pix_fmt'] == 'yuv420p10le'
    packets = [(int(p['pts']), int(p['pos']), int(p['size'])) for p in info['packets']]
    return stream, packets


def reference(exe, path):
    return tool(exe, '-i', path, '-an', '-pix_fmt', 'yuv420p10le', '-f', 'rawvideo', 'pipe:1')


def pack(args, path):
    stream, packets = video_probe(args.probe_tool, path)
    data = path.read_bytes()
    i = data.index(b'hvcC')
    n = struct.unpack_from('>I', data, i-4)[0]-8
    hvcc = data[i+4:i+4+n]
    assert len(hvcc) == n and n > 22 and hvcc[0] == 1
    samples = b''.join(struct.pack('<I', size)+data[pos:pos+size] for _, pos, size in packets)
    yuv = reference(args.reference, path)
    assert len(yuv) == stream['width']*stream['height']*3*len(packets)
    pts = [t for t, _, _ in packets]
    assert len(set(pts)) == len(pts)
    mapping = {p:i for i, p in enumerate(sorted(pts))}
    order = struct.pack(f'<{len(pts)}I', *(mapping[p] for p in pts))
    for suffix, value in [('.hvcc', hvcc), ('.packets', samples), ('.order', order), ('.yuv', yuv)]:
        dest = path.with_suffix(suffix)
        if dest.exists():
            assert dest.read_bytes() == value, f'stale development file: {dest}'
        else:
            dest.write_bytes(value)
    assert {v & 3 for v in yuv[:200000:2]} == {0, 1, 2, 3}
    print(path.name, len(packets), 'pictures, profile', hvcc[1]&31, 'ready', flush=True)


def generate(args, name, options):
    path = OUT/(name+'.mp4')
    if not path.exists():
        params = BASE
        if options is None:
            params = 'pools=none:frame-threads=1:info=0:log-level=error'
        elif options:
            if 'crf=' in options:
                params = params.replace(':qp=27', '')
            if 'deblock=' in options:
                params = params.replace(':no-deblock=1', '')
            params += ':'+options
        size = {'wpp':'320x192', 'crop':'174x98', 'ramp':'160x96'}.get(name, '192x128')
        src = f'testsrc2=size={size}:rate=24:duration=1,format=yuv420p10le'
        if name == 'ramp':
            # Integer steps of one code value, not expanded 8-bit pixels.
            src += ",geq=lum='64+X+Y*3+N':cb='256+X+Y+N':cr='768-X-Y-N'"
        elif name.startswith('weight-'):
            src += ',fade=in:s=0:n=24'
        tag = 'hev1' if name == 'hev1' else 'hvc1'
        target = path if name != 'lowqp' else OUT/'zero-source.mp4'
        if not target.exists():
            tool(args.encoder, '-n', '-f', 'lavfi', '-i', src, '-pix_fmt', 'yuv420p10le',
                 '-c:v', 'libx265', '-preset', 'medium', '-x265-params', params, '-tag:v', tag, target)
        if name == 'lowqp':
            # A 10-bit decoder may receive a negative SliceQpY. For IDR only,
            # switch slice_qp_delta from -26 to -31: both are 11-bit se(v),
            # with identical CABAC initialization after clipping QP to zero.
            # Decode the modified bitstream afresh, never reuse its original YUV.
            _, packets = video_probe(args.probe_tool, target)
            data = bytearray(target.read_bytes())
            for idx in (0, 12):
                at = packets[idx][1]+4
                header = int.from_bytes(data[at:at+5], 'big')
                assert data[at] == 40 and (header >> 7) & 2047 == 53
                data[at:at+5] = (header | (63<<7)).to_bytes(5, 'big')
            path.write_bytes(data)
    pack(args, path)


def demo(args):
    folder = ROOT/'build'/'codec'
    dest = OUT/'Twilight-10.mp4'
    if not dest.exists():
        params = ('pools=2:frame-threads=1:keyint=24:scenecut=0:open-gop=0:bframes=4:'
                  'b-adapt=0:b-pyramid=1:ref=3:wpp=1:info=0:log-level=error')
        tool(args.encoder, '-n', '-f', 'rawvideo', '-pix_fmt', 'yuv420p', '-s', '480x270',
             '-r', '24', '-i', folder/'demo.yuv', '-i', folder/'demo.wav', '-c:v', 'libx265',
             '-pix_fmt', 'yuv420p10le', '-tag:v', 'hvc1', '-x265-params', params, '-c:a', 'aac',
             '-b:a', '128k', '-aac_pns', '0', '-ar', '48000', '-ac', '1', dest)
    remux = dest.with_suffix('.mkv')
    if not remux.exists():
        tool(args.reference, '-n', '-i', dest, '-map', '0:v', '-map', '0:a', '-c', 'copy', remux)
    pack(args, dest)


def compare(path, args):
    path = path.resolve()
    stream, packets = video_probe(args.probe_tool, path)
    probe = invoke(path, 'probe', b'', args.host)
    assert not probe.returncode and len(probe.stdout) == HEADER.size, 'bad probe'
    magic, w, h, codec, rate, channels, count, scale, duration = HEADER.unpack(probe.stdout)
    assert (w, h, codec, count) == (stream['width'], stream['height'], 7, len(packets))
    assert (magic, channels, rate) in [(b'RPV1', 0, 48000), (b'RPV2', 1, 48000)]
    order = (count-1, 0, count//2+1, count//2, count//2-1, 1, 1, count-2, count//3, count-1)
    _, seeks, low, _ = compare_planes(path, args.reference, args.host, order=order)
    if not args.movies:
        assert low > 0, 'fixture did not exercise the low two bits'
    samples = (duration*rate+scale-1)//scale
    result = invoke(path, 'video', b'.'*((samples+959)//960), args.host)
    assert not result.returncode and result.stdout[:HEADER.size] == probe.stdout, 'bad control stream'
    cursor = HEADER.size + count*ENTRY.size
    index = list(ENTRY.iter_unpack(result.stdout[HEADER.size:cursor]))
    assert len(index) == count
    num, den = map(int, stream['time_base'].split('/'))
    first = min(p[0] for p in packets)
    mkv = path.suffix.lower() == '.mkv'
    for i, ((pts, off, size), (ts, pos, n)) in enumerate(zip(index, sorted(packets))):
        # One-byte video TrackNumber, no lacing: four bytes in the Matroska Block header.
        assert pts*den == (ts-first)*num*scale and (off, size) == (pos+4*mkv, n), ('index', i)
    pcm = bytearray()
    for start in range(-960, samples, 960):
        n = 0 if start < 0 else min(960, samples-start)
        assert STATUS.unpack_from(result.stdout, cursor) == (max(start, 0)+n, samples, rate, 4*n, 100, 0)
        cursor += STATUS.size
        pcm.extend(result.stdout[cursor:cursor+4*n])
        cursor += 4*n
    assert cursor == len(result.stdout) and len(pcm) == samples*4
    if channels:
        ref = tool(args.reference, '-i', path, '-vn', '-f', 's16le', 'pipe:1')
        if mkv:
            assert first*num*1000 == 21*den
            ref = ref[2048:]  # Original MP4 priming retained in Twilight's MKV remux.
        assert len(ref) == samples*2
        mono = array('h', ref)
        peak = max(abs(v-mono[i//2]) for i, v in enumerate(array('h', pcm)))
        assert peak <= 1, ('unexpected AAC S16 difference', peak)
        audio = f'{samples} audio pairs (max error {peak})'
    else:
        assert not any(pcm)
        audio = 'no soundtrack'
    print(f'{path.name}: {count} exact 10-bit frames + index, {seeks} seeks, {audio}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('movies', type=Path, nargs='*')
    parser.add_argument('--reference', type=Path, required=True)
    parser.add_argument('--probe-tool', type=Path, required=True)
    parser.add_argument('--encoder', type=Path)
    parser.add_argument('--generate-only', action='store_true')
    parser.add_argument('--extra', action='store_true')
    parser.add_argument('--demo', action='store_true', help='encode local original demo.yuv and demo.wav')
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
                           [demos/('Twilight-10.'+ext) for ext in ('mp4', 'mkv')])
    errors = []
    for path in paths:
        try:
            compare(path, args)
        except (AssertionError, OSError, ValueError, struct.error, subprocess.SubprocessError) as error:
            errors.append(path.name)
            print(f'FAIL {path.name}: {error}', file=sys.stderr, flush=True)
    if errors:
        raise SystemExit('Rejected or different: '+', '.join(errors))


if __name__ == '__main__':
    main()
