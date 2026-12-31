"""Non-blocking Rattle bridge. Windows accepts raw PCM; WSL runs the decoder."""
from dataclasses import dataclass, replace
from contextlib import ExitStack
import os
from pathlib import Path
import struct
import subprocess
import threading
import time
from . import video


ROOT = Path(__file__).resolve().parents[1]
PORTABLE = (ROOT.parent / 'python314._pth').is_file() and ROOT.name == 'app'
HEADER = struct.Struct('<IIIHBB')


@dataclass(frozen=True)
class Snapshot:
    state: str = 'idle'
    position: int = 0
    frames: int = 0
    rate: int = 0
    pcm: bytes = b''
    error: str = ''
    volume: int = 100
    muted: bool = False
    image: object | None = None
    video_index: int = -1
    color_label: str = ''
    display_ratio: tuple[int, int] | None = None


@dataclass
class _Request:
    path: Path
    volume: int
    muted: bool
    paused: bool
    start_frame: int = 0
    seek: float | None = None
    audio_number: int = 0


def _linux_path(path):
    path = path.absolute()
    if len(path.drive) != 2 or path.drive[1] != ':' or not path.is_absolute():
        raise RuntimeError('请从 Windows 本地盘符选择媒体文件。')
    return '/mnt/' + path.drive[0].lower() + path.as_posix()[2:]


def _command(mode, *args):
    # Resolve the system executable explicitly. Paths are separate argv entries,
    # including when a track or the extracted folder contains spaces or '&'.
    wsl = Path(os.environ['SystemRoot']) / 'System32' / 'wsl.exe'
    if not wsl.is_file():
        raise RuntimeError('未找到 WSL。请先配置 WSL2 和 Ubuntu。')
    command = [str(wsl), '-d', 'Ubuntu', '-e']
    if PORTABLE:
        core = ROOT / 'core' / 'rattleplayer'
        if not core.is_file():
            raise RuntimeError('未找到随包核心，请重新完整解压便携包。')
        if mode not in ('desktop', 'video', 'probe', 'frames', 'tracks'):
            raise RuntimeError('便携版仅支持 Windows 音频设备。')
        return command + [_linux_path(core), '--control' if mode == 'desktop' else '--'+mode, *args]
    return command + ['bash', 'scripts/wsl.sh', mode, *args]


def _frame_pipe():
    """Request a larger Windows pipe for the one high-volume YUV channel."""
    import _winapi
    import msvcrt

    def stream(handle, mode, flags, buffering):
        # Ownership passes from the Win32 handle to the file descriptor
        # and then to the Python stream. Close only the current owner.
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_BINARY | flags)
        except BaseException:
            _winapi.CloseHandle(handle)
            raise
        try:
            return os.fdopen(fd, mode, buffering=buffering)
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise

    read, write = _winapi.CreatePipe(None, 256*1024)
    try:
        reader = stream(read, 'rb', os.O_RDONLY, 65536)
    except BaseException:
        _winapi.CloseHandle(write)
        raise
    try:
        return reader, stream(write, 'wb', os.O_WRONLY, 0)
    except BaseException:
        reader.close()
        raise


def _launch(command, mode, **options):
    if mode == 'frames' and os.name == 'nt':
        try:
            reader, writer = _frame_pipe()
        except (ImportError, AttributeError, OSError):
            # A refused allocation must not disable playback.
            pass
        else:
            try:
                with writer:
                    proc = subprocess.Popen(command, stdout=writer, **options)
                proc.stdout = reader
                return proc
            except BaseException:
                reader.close()
                raise
    out = subprocess.DEVNULL if mode == 'sink' else subprocess.PIPE
    return subprocess.Popen(command, stdout=out, **options)


def _reply(player, command=b''):
    if command:
        player.stdin.write(command)
        player.stdin.flush()
    header = player.stdout.read(HEADER.size)
    if len(header) != HEADER.size:
        if not command and PORTABLE:
            raise RuntimeError('无法打开文件，请检查音频、WSL2 Ubuntu 及本地盘符挂载。')
        raise RuntimeError('无法读取音频，请检查文件格式、完整性和 WSL 核心构建。')
    pos, frames, rate, size, volume, flags = HEADER.unpack(header)
    if not frames or pos > frames or not rate or size > 3840 or size % 4 or volume > 100 or flags > 3:
        raise RuntimeError('播放核心返回无效状态，请重新构建。')
    pcm = player.stdout.read(size)
    if len(pcm) != size:
        raise RuntimeError('播放核心输出中断。')
    return Snapshot('paused' if flags & 1 else 'playing', pos, frames, rate, pcm,
                    volume=volume, muted=bool(flags & 2))


def _kill(processes):
    for proc in processes:
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass


class Transport:
    """Only the worker does pipe I/O. A new request invalidates all older replies."""

    def __init__(self, backend=None):
        self.backend = backend or ('windows' if PORTABLE else os.environ.get('RATTLEPLAYER_AUDIO', 'windows'))
        if self.backend not in ('windows', 'wsl'):
            self.backend = 'windows'
        self._changed = threading.Condition()
        self._request = None
        self._latest = Snapshot()
        self._closed = False
        self._processes = []
        self._watchdog = None
        self._thread = threading.Thread(target=self._worker, name='Rattle transport', daemon=True)
        self._thread.start()

    def snapshot(self):
        with self._changed:
            return self._latest

    def _switch(self, request):
        with self._changed:
            if self._closed:
                return
            if self._processes and self._watchdog is None:
                # Normal cancellation sends q and closes the PCM pipe. A stalled
                # WSL read/write must not indefinitely delay a later selection.
                self._watchdog = threading.Timer(0.8, _kill, args=(tuple(self._processes),))
                self._watchdog.daemon = True
                self._watchdog.start()
            self._request = request
            self._latest = Snapshot('loading', volume=request.volume, muted=request.muted) if request else Snapshot()
            self._changed.notify_all()

    def load(self, path, volume, muted, paused, start_frame=0, audio_number=0):
        self._switch(_Request(Path(path), max(0, min(100, int(volume))), bool(muted), bool(paused),
                              max(0, int(start_frame)), audio_number=audio_number))

    def stop(self):
        self._switch(None)

    def close(self):
        with self._changed:
            self.stop()
            self._closed = True
            self._changed.notify_all()
        self._thread.join(timeout=1.5)

    def _update(self, **changes):
        with self._changed:
            if self._request is not None:
                for field, value in changes.items():
                    setattr(self._request, field, value)
                self._changed.notify_all()

    def pause(self, paused):
        self._update(paused=bool(paused))

    def mute(self, muted):
        self._update(muted=bool(muted))

    def volume(self, volume):
        self._update(volume=max(0, min(100, int(volume))))

    def seek(self, fraction):
        self._update(seek=max(0.0, min(1.0, float(fraction))))

    def _open(self, request, mode, *args):
        proc = _launch(_command(mode, *args), mode, cwd=ROOT, stdin=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        with self._changed:
            self._processes.append(proc)
            if self._request is not request:
                _kill([proc])
        return proc

    def _finish(self):
        for proc in self._processes:
            try:
                proc.stdin.close()
            except OSError:
                pass
            if proc.stdout:
                proc.stdout.close()
            try:
                proc.wait(timeout=0.4)
            except subprocess.TimeoutExpired:
                _kill([proc])
                proc.wait()
        with self._changed:
            self._processes.clear()
            if self._watchdog is not None:
                self._watchdog.cancel()
                self._watchdog = None

    def _worker(self):
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._closed or self._request is not None)
                if self._closed:
                    return
                request = self._request
            try:
                result = self._play(request)
            except (OSError, subprocess.TimeoutExpired):
                result = Snapshot('error', error='请检查 WSL2 Ubuntu 和默认音频输出设备是否可用。')
            except (RuntimeError, ValueError) as error:
                result = Snapshot('error', error=str(error))
            finally:
                self._finish()
            with self._changed:
                if self._request is request:
                    # A seek during the last buffered PCM can arrive after
                    # the decoder has exited. Reopen with the same request.
                    if result is None or (result.state == 'ended' and request.seek is not None):
                        continue
                    self._latest = result
                    self._request = None

    def _play(self, request):
        movie = request.path.suffix.lower() in video.SUFFIXES
        args = [_linux_path(request.path)]
        if request.audio_number:
            args.append(str(request.audio_number))
        player = self._open(request, 'video' if movie else 'desktop', *args)
        with ExitStack() as stack:
            display = None
            if movie:
                stream = stack.enter_context(request.path.open('rb'))
                display = video.Presentation(player.stdout, stream)
                if display.info.codec in video.PLANAR:
                    display.decoder = video.AvcReader.connect(
                        lambda: self._open(request, 'frames', *args), display.info)
                    stack.callback(display.decoder.close)
            status = _reply(player)
            self._audio = None
            try:
                return self._pump(request, player, status, display)
            finally:
                if self._audio is not None:
                    self._audio.close()
                    self._audio = None

    def _pump(self, request, player, status, display):
        sink = None
        silent_video = display is not None and not display.info.channels
        last_write = 0.0
        deadline = time.monotonic()
        while status.position < status.frames:
            # Control the device first. Waiting on a discarded preview may
            # be slow, especially when the requested picture starts a GOP.
            with self._changed:
                if request is not self._request:
                    command = b'q'
                elif status.volume != request.volume:
                    command = bytes((ord('v'), request.volume))
                elif status.muted != request.muted:
                    command = b'm'
                elif request.paused and status.state != 'paused':
                    command = b' '
                elif request.seek is not None:
                    command = struct.pack('<cI', b'j', int(status.frames * request.seek))
                    request.seek = None
                    request.start_frame = 0
                elif request.start_frame:
                    # Restore before the first pull, without a float round-trip or
                    # a brief burst from the start of the file.
                    target = request.start_frame if request.start_frame < status.frames else 0
                    command = struct.pack('<cI', b'j', target)
                    request.start_frame = 0
                elif status.state == 'paused' and not request.paused:
                    # Discard queued PCM from the old time before resuming.
                    command = b' '
                else:
                    command = None
            if command is None:
                # Never hold the UI lock while reading or converting a frame.
                # Recheck for commands that arrived during this work before
                # publishing the clock or waiting for the next notification.
                shown = display.present(status, self._audio) if display else status
                with self._changed:
                    if (request is not self._request or request.seek is not None
                            or request.paused != (status.state == 'paused')
                            or request.volume != status.volume or request.muted != status.muted):
                        continue
                    self._latest = shown
                    wait = deadline - time.monotonic()
                    if request.paused:
                        self._changed.wait()
                        continue
                    # A PCM block lasts up to 20 ms. Sample the presentation
                    # clock between writes as well, so a 60 Hz picture need
                    # not wait for the next 50 Hz audio buffer completion.
                    if display and self._audio is not None and time.monotonic()-last_write < .05:
                        if self._audio.full():
                            wait = .004
                    if wait > 0 and not display:
                        self._changed.wait(wait)
                        continue
                    command = None if wait > 0 else b'.'
            if command is None:
                # Timed Condition.wait can round a few milliseconds to one
                # Windows timer tick. Sleep outside the lock for video only.
                time.sleep(min(wait, .004))
                continue
            if command == b'q':
                player.stdin.write(command)
                player.stdin.flush()
                return Snapshot()
            if self._audio is not None and command[:1] == b'j':
                self._audio.reset()
                deadline = time.monotonic()
            status = _reply(player, command)
            if display and command[:1] == b'j':
                display.reset(status.position)
                deadline = time.monotonic()
            if silent_video and command == b' ':
                deadline = time.monotonic()
            if self._audio is not None and command == b' ':
                self._audio.pause(status.state == 'paused')
                deadline = time.monotonic()
            if status.pcm:
                if silent_video:
                    # No device required. Frame selection follows monotonic time.
                    deadline += len(status.pcm) / 192000
                    continue
                if sink is None and self._audio is None:
                    if self.backend == 'windows':
                        from .win_audio import WaveOut
                        self._audio = WaveOut()
                    else:
                        sink = self._open(request, 'sink')
                with self._changed:
                    if request is not self._request:
                        continue
                if self._audio is not None:
                    self._audio.write(status.pcm)
                    last_write = time.monotonic()
                    # Let waveOut's bounded buffer queue pace the producer.
                else:
                    sink.stdin.write(status.pcm)
                    sink.stdin.flush()
                    deadline = max(deadline, time.monotonic() - 0.02) + len(status.pcm) / 192000

        # The decoder has closed its control channel, but up to five
        # packets can remain on the device. Pause that queue locally and
        # keep the displayed clock aligned until resume, seek or stop.
        if display and status.pcm:
            paused = False
            limit = time.monotonic() + 0.6
            while True:
                with self._changed:
                    if request is not self._request:
                        return Snapshot()
                    if request.seek is not None:
                        return None
                    want_pause = request.paused
                if paused != want_pause:
                    paused = want_pause
                    if self._audio is not None:
                        self._audio.pause(paused)
                    limit = time.monotonic() + 0.6
                tail = replace(status, state='paused', pcm=b'') if paused else status
                shown = display.present(tail, self._audio)
                with self._changed:
                    if (request is not self._request or request.seek is not None
                            or request.paused != paused):
                        continue
                    if not paused and (shown.position >= status.frames or time.monotonic() >= limit):
                        break
                    self._latest = shown
                    self._changed.wait(None if paused else .004)
        # The final packet may contain PCM. Drain it before advancing the queue.
        if self._audio is not None:
            self._audio.drain()
        elif sink is not None:
            sink.stdin.close()
            if sink.wait(timeout=6) != 0:
                raise RuntimeError('音频输出失败，请检查 WSLg 音频设备。')
        if player.wait(timeout=2) != 0:
            raise RuntimeError('播放核心异常退出。')
        if display:
            status = display.present(status, final=True)
        return replace(status, state='ended', pcm=b'')
