"""Optional Windows check against FFmpeg with zscale. See docs/HEVC.md."""
import argparse
from pathlib import Path
import struct
import subprocess
import sys

import numpy as np

from color_vectors import CASES, FOLDER, QUERY
import avc_color_vectors as avc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop.color import Color, image
from desktop.transport import _command, _linux_path


def compare(exe, path, tags):
    # Use the same 2x2 nearest-neighbour chroma placement as the desktop.
    # zscale's left-sited nearest mode shifts each vertical edge by a pixel.
    w, h = 384, 216
    hdr = tags[2] in (16, 18)
    options = ['chromalin=center', 'filter=point', 'range=full']
    if tags[3] == 2:
        options.append('matrixin=470bg')
    if hdr:
        options += ['transfer=linear', 'npl=100']
    vf = 'zscale=' + ':'.join(options) + ',format=gbrpf32le'
    buf = subprocess.check_output([exe, '-v', 'error', '-nostdin', '-i', path, '-frames:v', '1',
                                   '-vf', vf, '-f', 'rawvideo', 'pipe:1'], timeout=20)
    ref = np.frombuffer(buf, '<f4').reshape(3, h, w)[[2, 0, 1]].astype(np.float64)
    if hdr:
        # zscale supplies linear BT.2020 values in units of 100 cd/m².
        # Apply our player's static rendering intent separately in float64.
        r, g, b = ref
        luminance = .2627*r + .678*g + .0593*b
        rgb = np.array([1.660491*r - .587641*g - .072850*b,
                        -.124550*r + 1.132900*g - .008350*b,
                        -.018151*r - .100579*g + 1.118730*b])
        rgb = np.clip(rgb/(luminance+.8), 0, 1)
        ref = np.where(rgb < .0031308, 12.92*rgb, 1.055*rgb**(1/2.4)-.055)
    expected = np.rint(255*np.clip(ref.transpose(1, 2, 0), 0, 1))
    reply = subprocess.check_output(_command('frames', _linux_path(path)), cwd=ROOT,
                                    input=QUERY+struct.pack('<II', 0, 0xffffffff), timeout=20)
    assert reply[:12] == QUERY+struct.pack('<I4B', 4, *tags)
    assert struct.unpack_from('<II', reply, 12) == (0, len(reply)-20)
    actual = np.asarray(image(reply[20:], w, h, 10 if hdr else 8, Color(*reply[8:12])))
    # zscale's HLG channel-wise transfer differs from our luminance-dependent
    # system gain for colours. Only compare the neutral steps and ramp here.
    start = 112 if tags[2] == 18 else 0
    delta = abs(expected[start:]-actual[start:])
    print(path.name, 'frame 0:', delta.size//3, 'pixels, max channel delta', delta.max())
    assert delta.max() <= 1


if __name__ == '__main__':
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--reference', required=True)
    exe = args.parse_args().reference
    for name, tags, _ in CASES:
        compare(exe, FOLDER/name, tags)
    for name, _, tags, _ in avc.CASES:
        if tags[3] == 1:
            compare(exe, avc.FOLDER/name, tags)
