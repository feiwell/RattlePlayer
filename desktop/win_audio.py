"""Single-owner Windows PCM sink. Only Rattle interprets the input file."""
import ctypes as ct
import time


_UINT = ct.c_uint32
_WORD = ct.c_uint16
_PTR = ct.c_void_p
_SIZE = ct.c_size_t
_CAPACITY = 3840  # 20 ms at 48 kHz, stereo S16LE
_SLOTS = 5
_DONE = 1
_CALLBACK_EVENT = 0x50000
_MAPPER = 0xffffffff


class _Format(ct.Structure):
    _layout_ = 'ms'
    _pack_ = 1
    _fields_ = [('tag', _WORD), ('channels', _WORD), ('rate', _UINT),
                ('bytes_per_second', _UINT), ('alignment', _WORD),
                ('bits', _WORD), ('extra', _WORD)]


class _Header(ct.Structure):
    _fields_ = [('data', _PTR), ('length', _UINT), ('recorded', _UINT),
                ('user', _SIZE), ('flags', _UINT), ('loops', _UINT),
                ('next', _PTR), ('reserved', _SIZE)]


def _bind(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype = result
    fn.argtypes = args
    return fn


def _libraries():
    kernel = ct.WinDLL('kernel32', use_last_error=True)
    mm = ct.WinDLL('winmm')
    _bind(kernel, 'CreateEventW', _PTR, _PTR, ct.c_int, ct.c_int, ct.c_wchar_p)
    _bind(kernel, 'WaitForSingleObject', _UINT, _PTR, _UINT)
    _bind(kernel, 'CloseHandle', ct.c_int, _PTR)
    _bind(mm, 'waveOutOpen', _UINT, ct.POINTER(_PTR), _UINT, ct.POINTER(_Format), _SIZE, _SIZE, _UINT)
    _bind(mm, 'waveOutGetPosition', _UINT, _PTR, _PTR, _UINT)
    for name in ('waveOutPrepareHeader', 'waveOutWrite', 'waveOutUnprepareHeader'):
        _bind(mm, name, _UINT, _PTR, ct.POINTER(_Header), _UINT)
    for name in ('waveOutPause', 'waveOutRestart', 'waveOutReset', 'waveOutClose'):
        _bind(mm, name, _UINT, _PTR)
    return kernel, mm


def _check(result, action):
    if result:
        raise OSError(f'Windows 音频设备{action}失败（waveOut 错误 {result}）')


# A driver refusing reset/unprepare may still dereference a header. In that
# exceptional case keep the entire arena alive instead of risking a dangling
# native pointer. There is no background thread or Python audio callback.
_unreleased = []


class WaveOut:
    """48 kHz stereo PCM, up to five outstanding buffers owned by WinMM."""

    def __init__(self):
        self._kernel, self._mm = _libraries()
        self._device = _PTR()
        self._buffers = [ct.create_string_buffer(_CAPACITY) for _ in range(_SLOTS)]
        self._headers = [_Header(ct.addressof(buf), _CAPACITY) for buf in self._buffers]
        self._prepared = 0
        self._paused = False
        self._head = self._count = 0
        self._submitted = 0
        self._event = self._kernel.CreateEventW(None, False, False, None)
        if not self._event:
            raise OSError(f'无法创建 Windows 音频事件（{ct.get_last_error()}）')
        try:
            fmt = _Format(1, 2, 48000, 192000, 4, 16, 0)
            result = self._mm.waveOutOpen(ct.byref(self._device), _MAPPER, ct.byref(fmt),
                                          self._event, 0, _CALLBACK_EVENT)
            _check(result, '打开')
            for header in self._headers:
                _check(self._mm.waveOutPrepareHeader(self._device, ct.byref(header), ct.sizeof(header)), '准备缓冲区')
                self._prepared += 1
        except BaseException:
            self.close()
            raise

    def _ready(self):
        if not self._device.value or self._prepared != _SLOTS or self in _unreleased:
            raise RuntimeError('Windows 音频设备已经关闭')

    def _reap(self, maximum, timeout=1.0):
        # An event may signal several completions at once, or just an open.
        # Only WHDR_DONE on the oldest submitted buffer permits re-use.
        deadline = time.monotonic() + timeout
        while self._count:
            if self._headers[self._head].flags & _DONE:
                self._head = (self._head + 1) % _SLOTS
                self._count -= 1
            elif self._count <= maximum:
                return
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError('等待 Windows 音频设备归还缓冲区超时')
                status = self._kernel.WaitForSingleObject(self._event, max(1, int(remaining * 1000)))
                if status not in (0, 258):  # WAIT_OBJECT_0, WAIT_TIMEOUT
                    raise OSError(f'等待 Windows 音频设备失败（{ct.get_last_error()}）')

    def full(self):
        """Check for a free header without waiting for a device callback."""
        self._ready()
        self._reap(_SLOTS)
        return self._count == _SLOTS

    def write(self, pcm: bytes):
        self._ready()
        if not isinstance(pcm, bytes) or not 4 <= len(pcm) <= _CAPACITY or len(pcm) % 4:
            raise RuntimeError('PCM 数据必须是 1–960 个完整的 16 位双声道采样帧')
        self._reap(_SLOTS if self._paused else _SLOTS - 1)
        if self._count == _SLOTS:
            raise RuntimeError('暂停中的音频队列已满，请先恢复或重置')
        header = self._headers[(self._head + self._count) % _SLOTS]
        ct.memmove(header.data, pcm, len(pcm))
        header.length = len(pcm)
        _check(self._mm.waveOutWrite(self._device, ct.byref(header), ct.sizeof(header)), '提交音频')
        self._count += 1
        self._submitted += len(pcm) // 4

    def played_frames(self):
        """Device position since open/reset; extend the Windows DWORD using submitted frames."""
        self._ready()
        stamp = (_UINT * 3)(2, 0, 0)  # MMTIME, requested unit TIME_SAMPLES
        _check(self._mm.waveOutGetPosition(self._device, ct.byref(stamp), ct.sizeof(stamp)), '读取时钟')
        kind, value = stamp[0], stamp[1]
        if kind == 2:
            frames, wrap = value, 1 << 32
        elif kind == 4:  # TIME_BYTES
            frames, wrap = value // 4, 1 << 30
        elif kind == 1:  # TIME_MS
            frames, wrap = value * 48, (1 << 32) * 48
        else:
            raise RuntimeError('当前 Windows 音频设备没有可用的采样时钟')
        cycles = max(0, (self._submitted - frames + wrap//2) // wrap)
        return min(self._submitted, frames + cycles*wrap)

    def pause(self, paused: bool):
        self._ready()
        if bool(paused) != self._paused:
            fn = self._mm.waveOutPause if paused else self._mm.waveOutRestart
            _check(fn(self._device), '暂停' if paused else '恢复')
            self._paused = bool(paused)

    def reset(self):
        self._ready()
        _check(self._mm.waveOutReset(self._device), '重置')
        self._submitted = 0
        self._reap(0, 0.4)
        if self._paused:
            _check(self._mm.waveOutPause(self._device), '恢复暂停状态')

    def drain(self):
        self._ready()
        self._reap(_SLOTS)
        if self._paused and self._count:
            raise RuntimeError('暂停中的音频队列不能排空，请先恢复或重置')
        self._reap(0)

    def close(self):
        if not self._event:
            return
        try:
            if self._device.value:
                if self._count:
                    _check(self._mm.waveOutReset(self._device), '关闭前重置')
                    self._reap(0, 0.4)
                while self._prepared:
                    header = self._headers[self._prepared - 1]
                    result = self._mm.waveOutUnprepareHeader(self._device, ct.byref(header), ct.sizeof(header))
                    _check(result, '释放缓冲区')
                    self._prepared -= 1
                _check(self._mm.waveOutClose(self._device), '关闭')
                self._device = _PTR()
            if not self._kernel.CloseHandle(self._event):
                raise OSError(f'无法关闭 Windows 音频事件（{ct.get_last_error()}）')
            self._event = None
        except (RuntimeError, OSError):
            if self not in _unreleased:
                _unreleased.append(self)
            raise
        if self in _unreleased:
            _unreleased.remove(self)
