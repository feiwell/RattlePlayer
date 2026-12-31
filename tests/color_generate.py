"""Optional HEVC colour bars. Generate in a fresh directory and print reference digests.

    python -B tests/color_generate.py --encoder FFMPEG_WITH_X265 --out build/color-bars

The encoder and reference decoder are test tools only. No external images or video.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import struct
import subprocess


def frames(depth, full, kr, kb, count):
    # 384 x 216. Top: 75% bars, then 8 neutral steps and a continuous ramp.
    # A moving marker distinguishes frames even if all the bars look identical.
    scale = 1 << (depth-8)
    lo, span, chroma = (0, 255, 255) if full else (16, 219, 224)
    bars = []
    for i in range(8):
        r, g, b = (0 if i & mask else .75 for mask in (2, 4, 1))
        y = kr*r + (1-kr-kb)*g + kb*b
        bars.append((y, (b-y)/(2-2*kb), (r-y)/(2-2*kr)))

    def row(values):
        samples = [round((lo+span*y)*scale) for y in values]
        return struct.pack('<384H' if depth == 10 else '<384B', *samples)

    top = row(bar[0] for bar in bars for _ in range(48))*112
    steps = row((x//48)/7 for x in range(384))*48
    ramp = row(x/383 for x in range(384))*48
    uv = bytearray()
    for channel in (1, 2):
        samples = [round((128+chroma*bar[channel])*scale) for bar in bars for _ in range(24)]
        uv += struct.pack('<192H' if depth == 10 else '<192B', *samples)*56
        uv += struct.pack('<H' if depth == 10 else '<B', 128*scale)*(52*192)
    for i in range(count):
        pos = round(376*i/(count-1))
        marker = row(.75 if pos <= x < pos+8 else 0 for x in range(384))*8
        yield top+steps+ramp+marker+uv


def generate(encoder, reference, path, full, primaries, transfer, matrix):
    depth, count = (10, 72) if primaries == 9 else (8, 24)
    kr, kb = {1: (.2126, .0722), 2: (.299, .114), 9: (.2627, .0593)}[matrix]
    fmt = 'yuv420p10le' if depth == 10 else 'yuv420p'
    params = ('pools=none:frame-threads=1:keyint=12:open-gop=0:scenecut=0:bframes=3:'
              'b-adapt=0:qp=4:info=0:repeat-headers=0:log-level=error')
    signal = ['-color_range', 'pc' if full else 'tv']
    if primaries != 2:
        signal += ['-color_primaries', str(primaries), '-color_trc', str(transfer), '-colorspace', str(matrix)]
        # Set the SPS fields explicitly as well as the container tags.
        params += f':colorprim={primaries}:transfer={transfer}:colormatrix={matrix}'
    subprocess.run([encoder, '-nostdin', '-n', '-v', 'error', '-f', 'rawvideo',
                    '-pixel_format', fmt, '-video_size', '384x216', '-framerate', '24',
                    *signal, '-i', 'pipe:0', '-c:v', 'libx265', '-pix_fmt', fmt, '-x265-params', params,
                    *signal, '-tag:v', 'hvc1', '-fflags', '+bitexact', path],
                   input=b''.join(frames(depth, full, kr, kb, count)), check=True)
    decoded = subprocess.check_output([reference, '-nostdin', '-v', 'error', '-i', path,
                                       '-fps_mode', 'passthrough', '-f', 'rawvideo', 'pipe:1'])
    assert len(decoded) == 384*216*3//2*(2 if depth == 10 else 1)*count
    print(path.name, sha256(decoded).hexdigest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--encoder', required=True)
    parser.add_argument('--reference', help='Defaults to the encoder executable')
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    for name, tags in [('limited709.mp4', (0, 1, 1, 1)), ('full709.mkv', (1, 1, 1, 1)),
                       ('full.mp4', (1, 2, 2, 2)), ('Color-PQ.mp4', (0, 9, 16, 9)),
                       ('Color-HLG.mkv', (0, 9, 18, 9))]:
        generate(args.encoder, args.reference or args.encoder, args.out/name, *tags)
