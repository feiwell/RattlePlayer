"""WSL terminal bridge. Keys/status use the terminal; stdout is only PCM."""
import os
import select
import struct
import subprocess
import sys
import termios
import time
import tty

from playlist import MODES, Playlist


STATUS = struct.Struct('<IIIHBB')
ARROWS = {b'A': b'+', b'B': b'-', b'C': b'd', b'D': b'a'}


def clock(frames, rate):
    seconds = frames // rate
    return f'{seconds // 60:02d}:{seconds % 60:02d}'


def receive(player, size):
    data = player.stdout.read(size)
    if len(data) != size:
        raise RuntimeError('播放器未返回完整数据，请检查 WAV / FLAC / MP3 格式、文件长度和读取权限。')
    return data


def read_key(fd):
    key = os.read(fd, 1)
    if not key or key == b'\x04':
        return b'q'
    if key != b'\x1b':
        return key.lower()
    # Consume a whole cursor/function-key sequence: its digits and final A/D
    # must not become independent transport commands.
    if not select.select([fd], [], [], 0.03)[0] or os.read(fd, 1) not in (b'[', b'O'):
        return None
    while select.select([fd], [], [], 0.03)[0]:
        code = os.read(fd, 1)
        if not code or b'@' <= code <= b'~':
            return ARROWS.get(code)
    return None


def display(queue, pos, frames, rate, volume, flags):
    state = '暂停' if flags & 1 else '播放'
    mute = '静音' if flags & 2 else '    '
    modes = ''
    if len(queue.order) > 1 or queue.mode or queue.shuffle:
        modes = f'  {MODES[queue.mode]}  随机{"开" if queue.shuffle else "关"}'
    print(f'\r{state}  {clock(pos, rate)} / {clock(frames, rate)}  '
          f'{100 * pos // frames:3d}%  音量 {volume:3d}%  {mute}{modes}\x1b[K',
          end='', file=sys.stderr, flush=True)


def interact(player, fd, queue, restore, deadline):
    refresh = 0
    if restore:
        # Set gain, mute and pause before requesting the first PCM block.
        player.stdin.write(restore)
        player.stdin.flush()
        for _ in restore:
            receive(player, STATUS.size)
    while True:
        pos, frames, rate, size, volume, flags = STATUS.unpack(receive(player, STATUS.size))
        if size:
            sys.stdout.buffer.write(receive(player, size))
            sys.stdout.buffer.flush()
            # Pace the device pipe; do not queue seconds of obsolete audio on a seek.
            deadline = max(deadline + size / 192000, time.monotonic())
        paused = flags & 1
        now = time.monotonic()
        if not size or now >= refresh or pos == frames:
            display(queue, pos, frames, rate, volume, flags)
            refresh = now + 0.1
        if pos == frames:
            key = None
            break

        # Stay blocked while paused. Control commands return a status but no PCM.
        while True:
            wait = None if paused else max(0, deadline - time.monotonic())
            ready, _, _ = select.select([fd], [], [], wait)
            if not ready:
                key = b'.'
                break
            key = read_key(fd)
            if key == b'r':
                queue.mode = (queue.mode + 1) % len(MODES)
            elif key == b's':
                queue.toggle_shuffle()
            elif key and key in b' mqad+-0123456789np':
                break
            else:
                continue
            display(queue, pos, frames, rate, volume, flags)
        switching = key in (b'q', b'n', b'p')
        player.stdin.write(b'q' if switching else key)
        player.stdin.flush()
        if switching:
            break
    if player.wait() != 0:
        raise RuntimeError('播放器异常退出。')
    restore = b'-' * ((100 - volume) // 5)
    if flags & 2:
        restore += b'm'
    if paused:
        restore += b' '
    return key, restore, deadline


def main(binary, *paths):
    if not paths:
        raise RuntimeError('请提供至少一个 WAV、FLAC 或 MP3 文件。')
    fd = sys.stdin.fileno()
    if not os.isatty(fd):
        raise RuntimeError('交互模式需要终端；非交互播放请使用 play。')
    original = termios.tcgetattr(fd)
    queue = Playlist(paths)
    restore = b''
    deadline = time.monotonic()
    try:
        tty.setcbreak(fd)
        print('空格 暂停/继续   ↑↓ 音量   M 静音   ←→ ±5秒   0–9 定位   Q 退出',
              file=sys.stderr, flush=True)
        print('P/N 上一首/下一首   R 循环模式   S 随机开关', file=sys.stderr, flush=True)
        while True:
            if len(paths) > 1:
                name = ''.join(c if c.isprintable() else '?' for c in os.path.basename(queue.path))
                print(f'[{queue.index + 1}/{len(paths)}] {name}', file=sys.stderr, flush=True)
            with subprocess.Popen([binary, '--control', queue.path], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE) as player:
                key, restore, deadline = interact(player, fd, queue, restore, deadline)
            if not queue.advance(key):
                break
            print(file=sys.stderr)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, original)
        print(file=sys.stderr)


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError) as error:
        sys.exit(str(error))
