"""Optional HEVC synthetic matrix. FFmpeg and FFprobe are test tools only.

    python -B tests/hevc_interop.py --encoder X265_FFMPEG --reference FFMPEG --probe-tool FFPROBE --generate-only
    python -B tests/hevc_interop.py --reference FFMPEG --probe-tool FFPROBE --extra
    python -B tests/hevc_interop.py --reference FFMPEG --probe-tool FFPROBE --host PLAYER INPUT.mp4

With no explicit files compare the small IP/IDR matrix plus the two bundled
Twilight remuxes. --extra adds separate filter, partition and QP stress cases.
"""
import argparse
from array import array
import json
from pathlib import Path
import struct
import sys

from profile_interop import ENTRY, HEADER, STATUS, ROOT, invoke, pictures, tool


OUT = ROOT/'build'/'hevc-vectors'
FIXTURES = ROOT/'tests'/'fixtures'/'hevc'
BASE = ('pools=none:frame-threads=1:keyint={keyint}:bframes=0:ref=1:wpp=0:'
        'temporal-mvp=0:weightp=0:open-gop=0:sao=0:no-deblock=1:aq-mode=0:'
        'cutree=0:scenecut=0:qp=27:repeat-headers=0:info=0')
CASES = {
    'i': ('128x96', 1, ''),
    'p': ('128x96', 6, ''),
}
EXTRA = {
    'i-db': ('128x96', 1, 'deblock=0'),
    'p-db': ('128x96', 6, 'deblock=0'),
    'i-sao': ('128x96', 1, 'sao=1'),
    'p-sao': ('128x96', 6, 'sao=1'),
    'i-filter': ('128x96', 1, 'deblock=0:sao=1'),
    'p-filter': ('128x96', 6, 'deblock=0:sao=1'),
    'p-ctu16': ('128x96', 6, 'ctu=16:max-tu-size=16'),
    'p-ctu32': ('128x96', 6, 'ctu=32'),
    'p-crop': ('174x98', 6, ''),
    'p-sign': ('128x96', 6, 'signhide=0'),
    'p-tu': ('160x112', 6, 'tu-intra-depth=3:tu-inter-depth=3'),
    'p-qp12': ('128x96', 6, 'qp=12'),
    'p-qp41': ('128x96', 6, 'qp=41'),
    'p-aq': ('176x100', 6, 'crf=26:aq-mode=2'),
    'p-amp': ('160x112', 6, 'rect=1:amp=1:rd=5'),
    'p-hev1': ('128x96', 6, 'repeat-headers=1'),
}
EXTENDED = {
    'p-tmvp': ('320x192', 6, 'temporal-mvp=1'),
    'p-wpp': ('320x192', 6, 'pools=2:wpp=1'),
    'p-wpp-tmvp': ('320x192', 6, 'pools=2:wpp=1:temporal-mvp=1'),
}


def video_probe(probe, path):
    info = json.loads(tool(probe, '-select_streams', 'v:0', '-show_packets', '-show_entries',
                           'packet=pts,pos,size:stream=codec_name,pix_fmt,width,height,time_base',
                           '-of', 'json', path))
    stream, = info['streams']
    assert stream['codec_name'] == 'hevc' and stream['pix_fmt'] == 'yuv420p'
    packets = [(int(p['pts']), int(p['pos']), int(p['size'])) for p in info['packets']]
    return stream, packets


def generate(args, name, dimensions, keyint, options):
    path = OUT/(name+'.mp4')
    params = BASE.format(keyint=keyint)
    if 'crf=' in options:
        params = params.replace(':qp=27', '')
    if 'deblock=' in options:
        # x265's deblock=0 sets the offsets but does not re-enable a filter
        # disabled by no-deblock. Remove that option instead of appending both.
        params = params.replace(':no-deblock=1', '')
    if options:
        params += ':'+options
    tag = 'hev1' if name.endswith('hev1') else 'hvc1'
    if not path.exists():
        tool(args.encoder, '-n', '-f', 'lavfi', '-i', f'testsrc2=size={dimensions}:rate=24:duration=0.5',
             '-pix_fmt', 'yuv420p', '-c:v', 'libx265', '-x265-params', params, '-tag:v', tag, path)
    stream, packets = video_probe(args.probe_tool, path)
    assert len(packets) == 12 and f"{stream['width']}x{stream['height']}" == dimensions
    # Standalone decoder harness: hvcC bytes, LE32 sample sizes with the MP4
    # sample payloads unchanged, and the independent decoder's display planes.
    data = path.read_bytes()
    i = data.index(b'hvcC')
    n = struct.unpack_from('>I', data, i-4)[0]-8
    hvcc = data[i+4:i+4+n]
    assert len(hvcc) == n and n > 22 and hvcc[0] == 1
    samples = b''.join(struct.pack('<I', size)+data[pos:pos+size] for _, pos, size in packets)
    yuv = tool(args.reference, '-i', path, '-an', '-pix_fmt', 'yuv420p', '-f', 'rawvideo', 'pipe:1')
    assert len(yuv) == stream['width']*stream['height']*18
    for ext, raw in [('.yuv', yuv), ('.hvcc', hvcc), ('.packets', samples)]:
        target = path.with_suffix(ext)
        if target.exists():
            assert target.read_bytes() == raw, f'outdated development vector: {target}'
        else:
            target.write_bytes(raw)
    print(f'{path.name}: {dimensions}, {len(packets)} packets, reference ready', flush=True)


def compare(path, args):
    path = path.resolve()
    stream, packets = video_probe(args.probe_tool, path)
    probe = invoke(path, 'probe', b'', args.host)
    if probe.returncode or len(probe.stdout) != HEADER.size:
        raise AssertionError(f'probe rejected, rc={probe.returncode}, {probe.stderr[-160:]!r}')
    magic, w, h, codec, rate, channels, count, scale, duration = HEADER.unpack(probe.stdout)
    assert (w, h, codec, count) == (stream['width'], stream['height'], 6, len(packets))
    assert (magic, channels, rate) in [(b'RPV1', 0, 48000), (b'RPV2', 1, 48000)]
    yuv = tool(args.reference, '-i', path, '-an', '-pix_fmt', 'yuv420p', '-f', 'rawvideo', 'pipe:1')
    seeks = pictures(path, args.host, w, h, count, yuv)
    samples = (duration*rate+scale-1)//scale
    result = invoke(path, 'video', b'.'*((samples+959)//960), args.host)
    assert not result.returncode and result.stdout[:HEADER.size] == probe.stdout, 'bad control stream'
    cursor = HEADER.size + count*ENTRY.size
    index = list(ENTRY.iter_unpack(result.stdout[HEADER.size:cursor]))
    num, den = map(int, stream['time_base'].split('/'))
    first = min(p[0] for p in packets)
    # FFprobe gives the Block start in Matroska. This fixture uses one-byte
    # TrackNumber and no lacing: the payload starts after four header bytes.
    mkv = path.suffix.lower() == '.mkv'
    for i, ((pts, off, size), (ts, pos, n)) in enumerate(zip(index, sorted(packets))):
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
        if mkv:  # The Twilight remux retains the leading 1024 mono AAC samples.
            assert first*num*1000 == 21*den
            ref = ref[2048:]
        assert len(ref) == samples*2
        mono = array('h', ref)
        peak = max(abs(v-mono[i//2]) for i, v in enumerate(array('h', pcm)))
        assert peak <= 1, ('unexpected AAC S16 difference', peak)
        audio = f'{samples} audio pairs (max error {peak})'
    else:
        assert not any(pcm)
        audio = 'no soundtrack'
    print(f'{path.name}: {count} exact frames + index, {seeks} seeks, {audio}', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('movies', type=Path, nargs='*')
    parser.add_argument('--reference', type=Path, required=True)
    parser.add_argument('--probe-tool', type=Path, required=True)
    parser.add_argument('--encoder', type=Path, help='prepare missing test streams using libx265')
    parser.add_argument('--generate-only', action='store_true', help='generate every development vector, then stop')
    parser.add_argument('--extra', action='store_true')
    parser.add_argument('--extended', action='store_true', help='add WPP and temporal MVP cases')
    parser.add_argument('--host', type=Path, help='Rust adapter; omitted for the WSL build')
    args = parser.parse_args()
    cases = {**CASES, **(EXTRA if args.extra or args.generate_only else {})}
    if args.extended:
        cases.update(EXTENDED)
    if args.host:
        args.host = args.host.resolve()
    if args.generate_only and not args.encoder:
        parser.error('--generate-only requires --encoder')
    if args.encoder:
        OUT.mkdir(exist_ok=True, parents=True)
        for name, config in cases.items():
            generate(args, name, *config)
        if args.generate_only:
            return
    paths = args.movies or ([OUT/(name+'.mp4') for name in cases] +
                           [FIXTURES/('Twilight-HEVC.'+ext) for ext in ('mp4', 'mkv')])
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
