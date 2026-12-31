"""Device-free MKV track selection, embedded captions and AC-3 regressions."""
from array import array
from pathlib import Path
import struct
import subprocess
import tempfile

from mkv_vectors import HEADER, ENTRY, STATUS, FIXTURES, _seek

MOVIE = FIXTURES/'Twilight-Tracks.mkv'


def call(binary, mode, track=None, keys=b'', path=MOVIE, ok=True):
    args = [str(binary), '--'+mode, str(path)]
    if track is not None:
        args.append(str(track))
    result = subprocess.run(args, input=keys, capture_output=True, timeout=40)
    assert result.returncode == int(not ok), (mode, track, path, result.returncode, result.stderr)
    return result.stdout


def directory(binary):
    raw = call(binary, 'tracks')
    assert struct.unpack_from('<4sIII', raw) == (b'RPT1', 2, 5, 8)
    cursor = 16
    for number, codec, rate, channels in [(2, 2, 48000, 1), (3, 3, 48000, 2),
                                         (4, 1, 44100, 1), (5, 4, 0, 0), (6, 5, 0, 0)]:
        n, kind, default, hz, ch, lang, name = struct.unpack_from('<7I', raw, cursor)
        assert (n, kind, default, hz, ch) == (number, codec, int(n in (2, 5)), rate, channels)
        cursor += 28
        assert raw[cursor:cursor+lang].decode() == {2:'zho', 3:'eng', 4:'und', 5:'zho', 6:'eng'}[n]
        assert raw[cursor+lang:cursor+lang+name].decode()
        cursor += lang+name
    source = MOVIE.read_bytes()
    counts = {5:0, 6:0}
    assert len(raw)-cursor == 8*32
    for n, start, end, offset, size in struct.iter_unpack('<IQQQI', raw[cursor:]):
        i = counts[n]
        assert start == 2000000*i and end == start+(2000000 if i == 3 else 1850000)
        text = source[offset:offset+size].decode()
        if i == 2:
            assert text.endswith('看，船灯亮了。' if n == 5 else 'Look, the lantern is lit.')
        counts[n] += 1
    assert counts == {5:4, 6:4}


def playback(binary, number, magic, rate, channels):
    header = call(binary, 'probe', number)
    assert HEADER.unpack(header) == (magic, 480, 270, 5, rate, channels, 192, 1000000, 8000000)
    step = rate//50
    # Include positions before and after the first AC-3 frame transition,
    # the last packet's padded tail and a backwards seek on a FIR boundary.
    targets = (0, 1279, 1280, 1536, 129011, 8*rate-step-1, 44100)
    keys = b' '+b''.join(_seek(t)+b' . ' for t in targets)+_seek(0)+b' '+b'.'*400
    raw = call(binary, 'video', number, keys)
    assert raw[:HEADER.size] == header
    cursor = HEADER.size + 192*ENTRY.size

    def check(pos, size=0, pause=0):
        nonlocal cursor
        got = STATUS.unpack_from(raw, cursor)
        assert got == (pos, 8*rate, rate, size, 100, pause), (number, got, pos)
        cursor += STATUS.size + size
        return raw[cursor-size:cursor]

    check(0)
    check(0, pause=1)
    parts = []
    for t in targets:
        pos = t if rate == 48000 else t//147*147
        check(pos, pause=1)
        check(pos)
        parts.append((pos*48000//rate, check(pos+step, 3840)))
        check(pos+step, pause=1)
    check(0, pause=1)
    check(0)
    pcm = b''.join(check(step*(i+1), 3840) for i in range(400))
    assert cursor == len(raw) and len(pcm) == 384000*4
    for start, block in parts:
        assert block == pcm[start*4:start*4+3840], (number, 'seek', start)
    return pcm


def check_multitrack(binary):
    directory(binary)
    assert call(binary, 'probe') == call(binary, 'probe', 2)
    keys = struct.pack('<4I', 96, 1, 191, 25)
    reference = call(binary, 'frames', keys=keys)
    for n in (2, 3, 4):
        assert call(binary, 'frames', n, keys) == reference
    aac = playback(binary, 2, b'RPV2', 48000, 1)
    ac3 = playback(binary, 3, b'RPV3', 48000, 2)
    pcm = playback(binary, 4, b'RPV1', 44100, 1)
    assert len({aac, ac3, pcm}) == 3
    assert not any(ac3[-256*4:])
    # Left/right tones at 440/660 Hz for the first 180 ms of each second.
    samples = array('h', ac3)
    for lane, crossings in [(0,44), (1,66)]:
        wave = samples[1920*2+lane:6720*2:2]
        assert 750 < max(wave) < 1000 and -1000 < min(wave) < -750
        assert abs(sum(a < 0 <= b for a, b in zip(wave, wave[1:]))-crossings) <= 1
    assert max(array('h', pcm[19200*4:25920*4])) > 750
    for n in (0, 1, 5, 6, 7, 'a', '-1', '4294967296'):
        assert not call(binary, 'probe', n, ok=False)
    assert not call(binary, 'probe', 2, path=FIXTURES/'Twilight.mp4', ok=False)
    assert not call(binary, 'tracks', 2, ok=False)
    # Corrupt each CRC region of the first 192 kbps syncframe independently.
    raw = MOVIE.read_bytes()
    pos = 11800 + 4  # ffprobe first a:1 packet position plus Matroska block header
    assert raw[pos:pos+2] == b'\x0b\x77' and raw[pos+4:pos+6] == b'\x14\x40'
    with tempfile.TemporaryDirectory() as directory_name:
        path = Path(directory_name)/'broken.mkv'
        for i in (pos+24, pos+720):
            path.write_bytes(raw[:i]+bytes([raw[i]^1])+raw[i+1:])
            out = call(binary, 'video', 3, b'.', path, ok=False)
            assert len(out) == HEADER.size + 192*ENTRY.size + STATUS.size
            assert call(binary, 'video', 2, b'.q', path).endswith(aac[:3840])
    print('MKV tracks: 3 audio, 8 embedded cues, 21 audio seeks, 12 picture requests, 10 bad selections and 2 CRC errors passed')


if __name__ == '__main__':
    import sys
    check_multitrack(Path(sys.argv[1]).resolve())
