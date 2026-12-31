"""Regenerate the AVC patterns and print independent I420 digests.

    python -B tests/avc_color_generate.py --encoder FFMPEG_WITH_X264 --out build/avc-color-lab/bars

Use a fresh output directory. Only this optional step needs FFmpeg with
libx264 and trace_headers. The offline tests use the checked-in clips.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import re
import struct
import subprocess

from color_generate import frames


def check_sps(exe, path, tags):
    # Read the bitstream itself, even when the MP4 colr box disagrees.
    trace = subprocess.run([exe, '-nostdin', '-v', 'info', '-i', path, '-c:v', 'copy',
                            '-bsf:v', 'trace_headers', '-frames:v', '1', '-f', 'null', '-'],
                           stderr=subprocess.PIPE, check=True).stderr.decode(errors='replace')
    fields = dict(re.findall(r'\b(\w+)\s+[01]+ = (\d+)', trace))
    expected = dict(bit_depth_luma_minus8=0, bit_depth_chroma_minus8=0, chroma_format_idc=1,
                    num_units_in_tick=1, time_scale=48, video_signal_type_present_flag=int(bool(tags)))
    if tags:
        expected.update(video_full_range_flag=tags[0], colour_description_present_flag=1,
                        colour_primaries=tags[1], transfer_characteristics=tags[2],
                        matrix_coefficients=tags[3])
    for key, value in expected.items():
        assert fields.get(key) == str(value), (path, key, fields.get(key), value)


def generate(encoder, reference, path, count, tags, conflict=False):
    full, primaries, transfer, matrix = tags or (0, 2, 2, 2)
    kr, kb = (.2126, .0722) if matrix == 1 else (.299, .114)
    signal = []
    if tags:
        signal = ['-color_range', 'pc' if full else 'tv', '-color_primaries', str(primaries),
                  '-color_trc', str(transfer), '-colorspace', str(matrix)]
    params = 'threads=1:keyint=12:scenecut=0:bframes=3:b-adapt=0:open-gop=0:force-cfr=1'
    subprocess.run([encoder, '-nostdin', '-n', '-v', 'error', '-f', 'rawvideo',
                    '-pixel_format', 'yuv420p', '-video_size', '384x216', '-framerate', '24',
                    *signal, '-i', 'pipe:0', '-an', '-c:v', 'libx264', '-qp', '4',
                    '-x264-params', params, *signal, '-fflags', '+bitexact', path],
                   input=b''.join(frames(8, full, kr, kb, count)), check=True)
    if conflict:
        # Leave the SPS and all box lengths intact. Change all four nclx fields.
        data = path.read_bytes()
        original = b'colrnclx' + struct.pack('>HHHB', primaries, transfer, matrix, full << 7)
        assert data.count(original) == 1
        path.write_bytes(data.replace(original, b'colrnclx' + struct.pack('>HHHB', 6, 6, 1, 0)))
    if not tags:
        assert b'colr' not in path.read_bytes()
    check_sps(encoder, path, tags)
    # Preserve native full-range yuvj420p. Forcing yuv420p can rescale the codes.
    decoded = subprocess.check_output([reference, '-nostdin', '-v', 'error',
                                       '-noauto_conversion_filters', '-i', path,
                                       '-fps_mode', 'passthrough', '-f', 'rawvideo', 'pipe:1'])
    assert len(decoded) == count*384*216*3//2
    print(path.name, sha256(decoded).hexdigest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--encoder', required=True)
    parser.add_argument('--reference', help='Defaults to the encoder executable')
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    ref = args.reference or args.encoder
    generate(args.encoder, ref, args.out/'AVC-709-Full.mp4', 48, (1, 1, 1, 1))
    generate(args.encoder, ref, args.out/'AVC-709-Limited.mkv', 48, (0, 1, 1, 1))
    generate(args.encoder, ref, args.out/'AVC-Untagged.mp4', 24, None)
    generate(args.encoder, ref, args.out/'AVC-Conflict.mp4', 24, (1, 1, 13, 6), conflict=True)
