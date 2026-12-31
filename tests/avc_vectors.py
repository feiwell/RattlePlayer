"""Offline bitstream comparison. Reference generation is documented in docs/AVC-AAC.md."""
from array import array
from hashlib import sha256
from pathlib import Path
import struct
import subprocess
import tempfile
import zlib

FIXTURES = Path(__file__).resolve().parent/'fixtures'
GOLDEN = 'd979fdb3c527ce3a1f8b77e6ed3084ed0bcd91ed2c0c4df6b34d97d8b167ce8c'


def request(binary, mode, path, keys=b'', success=True):
    proc = subprocess.run([str(binary), '--'+mode, str(path)], input=keys, capture_output=True, timeout=25)
    if proc.returncode != int(not success):
        raise AssertionError(f'{mode} {path.name}: exit {proc.returncode}, {len(proc.stdout)} bytes {proc.stderr!r}')
    return proc.stdout


def check_avc(binary):
    path = FIXTURES/'baseline.mp4'
    info = request(binary, 'probe', path)
    assert struct.unpack('<4sIIIIIIQQ', info) == (b'RPV2', 320, 180, 5, 48000, 2, 50, 12800, 25600)
    order = [*range(50), 0, 13, 49, 2, 2, 37, 12]
    frames = request(binary, 'frames', path, struct.pack(f'<{len(order)}I', *order))
    size = 320*180*3//2
    assert len(frames) == len(order)*(size+8)
    checks = sha256()
    for i, index in enumerate(order):
        pos = (8+size)*i
        assert struct.unpack_from('<II', frames, pos) == (index, size)
        data = frames[pos+8:pos+8+size]
        if i < 50:
            checks.update(data)
        else:
            begin = index*(size+8)+8
            assert data == frames[begin:begin+size], ('IDR reconstruction', index)
    assert checks.hexdigest() == GOLDEN, 'AVC YUV differs from the reference decoder'

    def seek(target):
        return b'j'+struct.pack('<I', target)
    targets = (33075, 1, 80531, 960, 44564)
    commands = b' ' + b''.join(seek(t)+b' . ' for t in targets) + seek(0) + b' ' + b'.'*100
    data = request(binary, 'video', path, commands)
    assert data[:len(info)] == info
    pos = len(info) + 20*50
    def status(frame, size=0, paused=0):
        nonlocal pos
        actual = struct.unpack_from('<IIIHBB', data, pos)
        assert actual == (frame, 96000, 48000, size, 100, paused), actual
        pos += 16 + size
        return data[pos-size:pos]
    status(0)
    status(0, paused=1)
    parts = []
    for t in targets:
        status(t, paused=1)
        status(t)
        parts.append(status(t+960, 3840))
        status(t+960, paused=1)
    status(0, paused=1)
    status(0)
    pcm = b''.join(status(i*960, 3840) for i in range(1, 101))
    assert pos == len(data)
    for target, part in zip(targets, parts):
        assert part == pcm[4*target:4*(target+960)], ('AAC preroll', target)
    reference = zlib.decompress((FIXTURES/'baseline.s16.zlib').read_bytes())
    assert len(reference) == len(pcm) == 384000
    error = max(abs(a-b) for a,b in zip(array('h', reference), array('h', pcm)))
    assert error <= 1, f'AAC-LC maximum error {error}'

    original = path.read_bytes()
    with tempfile.TemporaryDirectory() as folder:
        bad = Path(folder)/'bad.mp4'
        def corrupt(at, replacement):
            bad.write_bytes(original[:at]+replacement+original[at+len(replacement):])
        for at, replacement in [(original.index(b'avcC')+5, b'\x64'),
                                (original.index(b'stss')+12, b'\0\0\0\x02'),
                                (original.index(b'esds')+4, b'\xff')]:
            corrupt(at, replacement)
            request(binary, 'probe', bad, success=False)
        _, first, _ = struct.unpack_from('<QQI', data, len(info))
        corrupt(first, b'\xff'*4)
        request(binary, 'frames', bad, bytes(4), success=False)
        request(binary, 'frames', path, struct.pack('<I', 50), success=False)
        request(binary, 'frames', path, b'\0\0', success=False)
    print(f'AVC: 50 exact I420 frames + 7 seeks; AAC-LC: 96000 pairs (max error {error}) + 5 seeks; 6 invalid cases passed')
