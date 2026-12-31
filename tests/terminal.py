"""Exercise real terminal key handling without connecting to a sound device."""
import os
import pty
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

from check import ROOT, chunk, fmt, riff


def until(process, text):
    deadline = time.monotonic() + 5
    data = bytearray()
    while text.encode() not in data:
        wait = max(0, deadline - time.monotonic())
        if not select.select([process.stderr], [], [], wait)[0]:
            raise AssertionError(f'timeout waiting for {text}: {data!r}')
        part = os.read(process.stderr.fileno(), 4096)
        if not part:
            raise AssertionError(f'EOF waiting for {text}: {data!r}')
        data.extend(part)
    return data.decode(errors='replace')


def exercise(binary, path, master, slave, pcm):
    original = termios.tcgetattr(slave)
    command = [sys.executable, ROOT / 'scripts/terminal.py', binary, path]
    sample = struct.pack('<hh', -1000, 2000)
    path.write_bytes(riff(fmt() + chunk(b'data', sample * (48000 * 12))))
    with subprocess.Popen(command, stdin=slave, stdout=pcm, stderr=subprocess.PIPE) as proc:
        try:
            until(proc, '音量 100%')
            os.write(master, b' ')
            until(proc, '暂停')
            before = pcm.tell()
            os.write(master, b'5')
            until(proc, '00:06 / 00:12')
            os.write(master, b'\x1b[D')
            until(proc, '00:01 / 00:12')
            os.write(master, b'\x1b[C')
            until(proc, '00:06 / 00:12')
            os.write(master, b'\x1b[B')
            until(proc, '音量  95%')
            os.write(master, b'\x1b[A')
            until(proc, '音量 100%')
            os.write(master, b'-')
            until(proc, '音量  95%')
            os.write(master, b'M')
            until(proc, '静音')
            assert pcm.tell() == before, 'PCM advanced while paused'
            os.write(master, b' ')
            until(proc, '播放')
            until(proc, '播放')  # A later progress update follows real PCM writes.
            os.write(master, b' ')
            until(proc, '暂停')
            after = pcm.tell()
            assert after > before
            os.write(master, b'm ')
            until(proc, '播放')
            until(proc, '播放')
            os.write(master, b'Q')
            assert proc.wait(timeout=5) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
    assert original == termios.tcgetattr(slave), 'terminal not restored on quit'
    pcm.seek(before)
    assert pcm.read(after - before) == bytes(after - before)
    tail = pcm.read()
    assert tail and tail == struct.pack('<hh', -950, 1900) * (len(tail) // 4)
    for data, code in [(riff(fmt() + chunk(b'data', sample)), 0), (b'invalid', 1)]:
        path.write_bytes(data)
        run = subprocess.run(command, stdin=slave, capture_output=True, timeout=5)
        assert run.returncode == code, run.stderr
        assert run.stdout == (sample if not code else b'')
        assert original == termios.tcgetattr(slave), 'terminal not restored on exit'
    print('Terminal controls, end of track and error cleanup passed (no audio device)')


def playlist(binary, folder, master, slave, pcm):
    original = termios.tcgetattr(slave)
    names = ['第一首.wav', 'two \x1b[31m\n.wav', 'third.wav']
    paths = [folder / name for name in names]
    command = [sys.executable, ROOT / 'scripts/terminal.py', binary, *paths]
    samples = [struct.pack('<hh', -1000 * i, 2000 * i) for i in (1, 2, 3)]
    for path, sample in zip(paths, samples):
        path.write_bytes(riff(fmt() + chunk(b'data', sample)))
    run = subprocess.run(command, stdin=slave, capture_output=True, timeout=5)
    assert run.returncode == 0 and run.stdout == b''.join(samples), run.stderr
    assert b'two ?[31m?.wav' in run.stderr and b'\x1b[31m' not in run.stderr
    assert original == termios.tcgetattr(slave)

    for path, sample in zip(paths, samples):
        path.write_bytes(riff(fmt() + chunk(b'data', sample * 96000)))
    with subprocess.Popen(command, stdin=slave, stdout=pcm, stderr=subprocess.PIPE) as proc:
        def press(keys, expected):
            os.write(master, keys)
            return until(proc, expected)

        try:
            until(proc, '音量 100%')
            press(b' ', '暂停')
            before = pcm.tell()
            press(b'-m', '音量  95%  静音')
            info = press(b'N', '音量  95%  静音')
            assert '[2/3] two' in info and '暂停' in info
            assert pcm.tell() == before
            press(b' ', '播放')
            until(proc, '播放')
            press(b' ', '暂停')
            after = pcm.tell()
            assert after > before
            press(b'm', '音量  95%')
            info = press(b'p', '音量  95%')
            assert '[1/3] 第一首' in info and '暂停' in info and '静音' not in info
            press(b' ', '播放')
            until(proc, '播放')
            press(b' ', '暂停')
            end = pcm.tell()

            # While paused, seeking beyond EOF drives the same transitions as EOF.
            press(b'r', '列表循环')
            assert '[3/3] third' in press(b'p', '暂停')
            press(b'd', '[1/3] 第一首')
            press(b'R', '单曲循环')
            press(b'd', '[1/3] 第一首')
            press(b'n', '[2/3] two')
            press(b'r', '播完停止')
            assert '[1/3] 第一首' in press(b'p', '暂停')
            press(b'S', '随机开')
            second = press(b'n', '暂停')
            third = press(b'n', '暂停')
            assert '[2/3]' in second and '[3/3]' in third
            assert ('third.wav' in second) != ('third.wav' in third)
            assert ('two ' in second) != ('two ' in third)
            assert ('third.wav' in press(b'p', '暂停')) == ('third.wav' in second)
            press(b's', '随机关')
            press(b'n', '暂停')
            assert '[1/3] 第一首' in press(b'n', '暂停')
            assert '[2/3] two' in press(b'n', '暂停')
            os.write(master, b'q')
            assert proc.wait(timeout=5) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
    assert original == termios.tcgetattr(slave)
    assert pcm.tell() == end and end > after
    pcm.seek(before)
    assert pcm.read(after - before) == bytes(after - before)
    assert pcm.read() == struct.pack('<hh', -950, 1900) * ((end - after) // 4)
    print('Playlist order, repeat, shuffle, previous/next and retained state passed')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryFile() as pcm:
        master, slave = pty.openpty()
        try:
            exercise(sys.argv[1], Path(folder) / 'track.wav', master, slave, pcm)
            playlist(sys.argv[1], Path(folder), master, slave, pcm)
        finally:
            os.close(master)
            os.close(slave)
