"""Recreate the two silent x265 clips and print independent plane digests.

    python -B tests/hevc_hrd_generate.py PATH_TO_FFMPEG

Uses the imageio-ffmpeg 7.1 Windows binary. Inspect the trace logs and
review the digests and bit offsets in hevc_hrd_vectors.py before replacing
the fixtures. The offline regression does not invoke FFmpeg.
"""
from hashlib import sha256
from pathlib import Path
import subprocess
import sys


OUT = Path(__file__).resolve().parents[1]/'build'/'hevc-hrd'
BASE = ('pools=none:frame-threads=1:wpp=0:keyint=12:bframes=3:b-adapt=0:scenecut=0:'
        'open-gop=0:info=0:repeat-headers=0:crf=27:vbv-maxrate=200:vbv-bufsize=400:'
        'hrd=1:log-level=error')


def generate(ffmpeg, name, pix, options, layers):
    path = OUT/name
    src = f'testsrc2=size=160x96:rate=24:duration=1,format={pix}'
    subprocess.run([ffmpeg, '-v', 'error', '-y', '-f', 'lavfi', '-i', src, '-c:v', 'libx265',
                    '-x265-params', BASE+options, '-tag:v', 'hvc1', path], check=True)
    trace = subprocess.run([ffmpeg, '-i', path, '-c', 'copy', '-bsf:v', 'trace_headers',
                            '-f', 'null', '-'], capture_output=True, check=True).stderr
    path.with_suffix('.log').write_bytes(trace)
    for field in (b'vui_hrd_parameters_present_flag', b'nal_hrd_parameters_present_flag'):
        assert any(field in line and line.endswith(b'= 1') for line in trace.splitlines())
    assert trace.count(b'cpb_cnt_minus1[') == layers and b'Buffering Period' in trace
    assert trace.count(b'Picture Timing') == 24
    raw = subprocess.check_output([ffmpeg, '-v', 'error', '-xerror', '-i', path,
                                   '-pix_fmt', pix, '-f', 'rawvideo', '-'])
    assert len(raw) == 160*96*3*24//(2 if pix == 'yuv420p' else 1)
    print(name, pix, sha256(raw).hexdigest())


if __name__ == '__main__':
    OUT.mkdir(parents=True, exist_ok=True)
    generate(sys.argv[1], 'main.mp4', 'yuv420p', ':colorprim=bt709:transfer=bt709:colormatrix=bt709', 1)
    generate(sys.argv[1], 'main10.mp4', 'yuv420p10le',
             ':temporal-layers=2:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc', 2)
