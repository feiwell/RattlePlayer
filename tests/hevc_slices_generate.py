"""Regenerate or audit the local x265 fixtures, without running the player.

    python -B tests/hevc_slices_generate.py --encoder X265_FFMPEG --reference FFMPEG --probe-tool FFPROBE --out build/hevc-slices-lab/new
    python -B tests/hevc_slices_generate.py --reference FFMPEG --probe-tool FFPROBE --verify-only

Bundled files use imageio FFmpeg 7.1 for encoding and FFmpeg/ffprobe 8.1.4
for remuxing and independent reference decoding. Use a fresh output directory.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
import subprocess


FIXTURES = Path(__file__).resolve().parent/'fixtures'
SOURCE = FIXTURES/'hevc10'/'Twilight-10.mp4'
TRACKS = FIXTURES/'Twilight-10-Tracks.mkv'
DEMO = 'Twilight-Slices10'
COMMON = 'pools=2:frame-threads=1:log-level=error:info=0:scenecut=0:wpp=1'
SIMPLE = 'ref=1:b-adapt=0:b-pyramid=0:open-gop=0:weightp=0:temporal-mvp=0:sao=0:deblock=0:qp=28'
OPEN = 'keyint=12:bframes=3:b-adapt=0:open-gop=1:b-pyramid=1:ref=3:qp=27'
MOVIE = 'keyint=24:bframes=4:b-adapt=0:b-pyramid=1:ref=3:open-gop=0:crf=20'
# Visible size, bit depth, CTU size, independent slices, x265 options.
# x265 deblock=0 enables filtering with zero offsets. no-deblock=1 disables it.
CASES = {
    'i':       (320, 192,  8, 32, 2, SIMPLE+':keyint=1:bframes=0'),
    'p':       (320, 192,  8, 32, 2, SIMPLE+':keyint=24:bframes=0'),
    'b':       (320, 192,  8, 32, 2, SIMPLE+':keyint=24:bframes=3'),
    'ten':     (320, 192, 10, 32, 2, SIMPLE+':keyint=24:bframes=3'),
    'i10':     (320, 192, 10, 64, 3, 'keyint=1:bframes=0:no-deblock=1:sao=0:temporal-mvp=0:qp=30'),
    'p10':     (320, 192, 10, 32, 3, 'keyint=12:bframes=0:sao=0:deblock=-2,-1:qp=26'),
    'sao':     (320, 192,  8, 32, 2, 'keyint=12:bframes=0:no-deblock=1:sao=1:temporal-mvp=0:qp=28'),
    'filter':  (320, 256,  8, 64, 4, 'keyint=12:bframes=3:b-adapt=0:deblock=1,1:sao=1:qp=28'),
    'crop':    (318, 238, 10, 32, 4, 'keyint=12:bframes=3:b-adapt=0:sao=1:qp=27'),
    'open':    (318, 194,  8, 64, 2, OPEN),
    'open10':  (320, 224, 10, 32, 4, OPEN),
}
DEMO_CASE = (480, 270, 10, 64, 3, MOVIE)


def pixel_format(depth):
    return 'yuv420p10le' if depth == 10 else 'yuv420p'


def generate(args):
    for name, case in [*CASES.items(), (DEMO, DEMO_CASE)]:
        w, h, depth, ctu, slices, options = case
        fmt = pixel_format(depth)
        params = f'{COMMON}:ctu={ctu}:slices={slices}:{options}'
        source = ['-f', 'lavfi', '-i', f'testsrc2=size={w}x{h}:rate=24:duration=1,format={fmt}', '-an']
        if name == DEMO:
            source = ['-i', SOURCE, '-map', '0:v', '-map', '0:a', '-c:a', 'copy']
        # Intra-only x265 repeats VPS/SPS/PPS inside each picture.
        tag = 'hev1' if name in ('i', 'i10') else 'hvc1'
        subprocess.run([args.encoder, '-nostdin', '-v', 'error', '-n', *source,
                        '-c:v', 'libx265', '-preset', 'medium' if name == DEMO else 'fast',
                        '-pix_fmt', fmt, '-tag:v', tag, '-x265-params', params,
                        args.out/(name+'.mp4')], check=True, timeout=30)

    # Keep the MP4's original AAC including priming. Shift its A/V together
    # to match the other tracks and both original subtitle timelines.
    subprocess.run([args.reference, '-nostdin', '-v', 'error', '-n', '-copyts',
                    '-itsoffset', '0.021', '-i', args.out/(DEMO+'.mp4'), '-i', TRACKS,
                    '-map', '0:v', '-map', '0:a', '-map', '1:a:1', '-map', '1:a:2',
                    '-map', '1:s', '-metadata:s:a:0', 'language=zho', '-c', 'copy',
                    '-fflags', '+bitexact', '-avoid_negative_ts', 'disabled',
                    args.out/(DEMO+'.mkv')], check=True)


def trace(reference, path, case, count):
    w, h, depth, ctu, slices, options = case
    result = subprocess.run([reference, '-nostdin', '-nostats', '-hide_banner', '-xerror',
                             '-i', path, '-map', '0:v', '-c', 'copy', '-bsf:v', 'trace_headers',
                             '-f', 'null', '-'], stderr=subprocess.PIPE, check=True)
    config, *pictures = result.stderr.decode(errors='replace').split('Packet: ')
    assert len(pictures) == count, path

    def fields(text, key):
        return [int(v) for v in re.findall(r'\b'+key+r'\s+[01]+ = (-?\d+)', text)]

    def value(key, default=None):
        return next(iter(fields(config, key)), default)

    assert value('dependent_slice_segments_enabled_flag') == value('tiles_enabled_flag') == 0
    assert value('entropy_coding_sync_enabled_flag') == 1
    assert value('pps_loop_filter_across_slices_enabled_flag') == 0
    assert value('bit_depth_luma_minus8') == value('bit_depth_chroma_minus8') == depth-8
    assert 1 << (3+value('log2_min_luma_coding_block_size_minus3')
                 +value('log2_diff_max_min_luma_coding_block_size')) == ctu
    assert value('conformance_window_flag') == int(bool(w%8 or h%8))
    assert value('pps_deblocking_filter_disabled_flag', 0) == int('no-deblock=1' in options)
    sao, tmvp = int('sao=0' not in options), int('temporal-mvp=0' not in options)
    assert value('sample_adaptive_offset_enabled_flag') == sao
    assert value('sps_temporal_mvp_enabled_flag') == tmvp
    columns, rows = (w+ctu-1)//ctu, (h+ctu-1)//ctu
    starts = [0]+fields(pictures[0], 'slice_segment_address')
    assert len(starts) == slices and all(x%columns == 0 for x in starts)
    entries = [(b-a)//columns-1 for a, b in zip(starts, starts[1:]+[rows*columns])]
    assert min(entries) >= 0
    types, nals = [], set()
    for i, picture in enumerate(pictures):
        vcl = [n for n in fields(picture, 'nal_unit_type') if n < 32]
        assert len(vcl) == slices and len(set(vcl)) == 1, (path, i)
        nals.update(vcl)
        assert fields(picture, 'first_slice_segment_in_pic_flag') == [1]+[0]*(slices-1)
        assert fields(picture, 'slice_segment_address') == starts[1:]
        assert fields(picture, 'num_entry_point_offsets') == entries
        kinds = fields(picture, 'slice_type')
        assert len(kinds) == slices and len(set(kinds)) == 1
        types.append('BPI'[kinds[0]])
        if sao:
            assert fields(picture, 'slice_sao_luma_flag') == [1]*slices
            assert fields(picture, 'slice_sao_chroma_flag') == [1]*slices
        if tmvp and kinds[0] != 2:
            assert fields(picture, 'slice_temporal_mvp_enabled_flag') == [1]*slices
    expected = 'I' if path.stem in ('i', 'i10') else 'IP' if 'bframes=0' in options else 'IPB'
    assert set(types) == set(expected), path
    if 'open-gop=1' in options:
        assert 21 in nals and nals.intersection((8, 9)), (path, 'missing CRA or RASL')
    print(path.name, 'CTU', ctu, 'starts', starts, 'WPP entries', entries,
          'I/P/B', [types.count(t) for t in 'IPB'], flush=True)


def probe(tool, path):
    return json.loads(subprocess.check_output([
        tool, '-v', 'error', '-show_entries',
        'stream=index,codec_name,width,height,pix_fmt,avg_frame_rate,time_base,extradata_hash:'
        'stream_disposition=default:stream_tags=language:packet=stream_index,pts,duration,pos,size,data_hash',
        '-show_data_hash', 'sha256', '-of', 'json', path]))


def packets(info, index):
    return [p for p in info['packets'] if p['stream_index'] == index]


def verify_tracks(args, mp4, mkv):
    original = probe(args.probe_tool, SOURCE)
    tracks = probe(args.probe_tool, TRACKS)
    for index in (0, 1):
        a, b = packets(mp4, index), packets(mkv, index)
        assert [p['data_hash'] for p in a] == [p['data_hash'] for p in b]
        if index == 1:
            assert a[0]['pts'] == -1024 and b[0]['pts'] == 0
            assert [(p['pts'], p['data_hash']) for p in a] == [
                (p['pts'], p['data_hash']) for p in packets(original, 1)]
            assert [p['pts'] for p in b] == [21+round(p['pts']/48) for p in a]
    assert len(mkv['streams']) == len(tracks['streams']) == 6
    assert mkv['streams'][1:] == tracks['streams'][1:]
    for index in range(2, 6):
        def timeline(info):
            return [(p['pts'], p.get('duration'), p['data_hash']) for p in packets(info, index)]
        assert timeline(mkv) == timeline(tracks), ('track', index)


def audit(args, path, case, info):
    w, h, depth, ctu, slices, _ = case
    demo = path.stem == DEMO
    mkv = path.suffix == '.mkv'
    count = 192 if demo else 24
    stream = info['streams'][0]
    assert len(info['streams']) == (6 if mkv else 2 if demo else 1)
    assert stream['codec_name'] == 'hevc' and stream['avg_frame_rate'] == '24/1'
    assert (stream['width'], stream['height'], stream['pix_fmt']) == (w, h, pixel_format(depth))
    assert stream['time_base'] == ('1/1000' if mkv else '1/12288')
    trace(args.reference, path, case, count)
    video = sorted(packets(info, 0), key=lambda p: p['pts'])
    assert len(video) == count
    index = sha256()
    data = path.read_bytes()
    for i, p in enumerate(video):
        assert p['pts'] == (21+round(i*1000/24) if mkv else i*512)
        pts = (p['pts']-21)*1000 if mkv else p['pts']
        # Matroska packet positions include the four-byte un-laced Block header.
        pos, size = int(p['pos'])+4*mkv, int(p['size'])
        assert 'SHA256:'+sha256(data[pos:pos+size]).hexdigest() == p['data_hash']
        index.update(struct.pack('<QQI', pts, pos, size))
    raw = subprocess.check_output([args.reference, '-nostdin', '-v', 'error', '-xerror',
                                   '-i', path, '-map', '0:v', '-fps_mode', 'passthrough',
                                   '-enc_time_base', 'demux',
                                   '-pix_fmt', pixel_format(depth), '-f', 'rawvideo', 'pipe:1'])
    size = w*h*3//2*(2 if depth == 10 else 1)
    assert len(raw) == count*size
    return dict(width=w, height=h, depth=depth, ctu=ctu, slices=slices,
                index_sha256=index.hexdigest(), yuv_sha256=sha256(raw).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--encoder')
    parser.add_argument('--reference', required=True)
    parser.add_argument('--probe-tool', required=True)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    if args.verify_only:
        args.out = args.out or FIXTURES/'hevc-slices'
    else:
        if not args.encoder or not args.out:
            parser.error('generation needs --encoder and --out')
        args.out.mkdir(parents=True, exist_ok=True)
        if any(args.out.iterdir()):
            parser.error('choose an empty output directory')
        generate(args)
    results = {}
    for name, case in CASES.items():
        path = args.out/(name+'.mp4')
        results[path.name] = audit(args, path, case, probe(args.probe_tool, path))
    movies = [args.out/(DEMO+ext) for ext in ('.mp4', '.mkv')]
    infos = [probe(args.probe_tool, path) for path in movies]
    verify_tracks(args, *infos)
    for path, info in zip(movies, infos):
        results[path.name] = audit(args, path, DEMO_CASE, info)
    assert len({results[p.name]['yuv_sha256'] for p in movies}) == 1
    manifest = args.out/'reference.json'
    if args.verify_only:
        assert results == json.loads(manifest.read_bytes()), 'fixture reference mismatch'
    else:
        manifest.write_bytes((json.dumps(results, indent=2)+'\n').encode())
    print('Verified', manifest)


if __name__ == '__main__':
    main()
