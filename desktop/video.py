"""Rattle video timeline: request AVC/HEVC planes or read independent pictures."""
from array import array
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from io import BytesIO
import os
import struct
import subprocess
import time

from PIL import Image

from .color import Color, image as color_image

SUFFIXES = ('.avi', '.mov', '.mp4', '.m4v', '.mkv')
CODECS = {1: 'Motion JPEG', 2: 'PNG', 3: 'RGB24', 4: 'RGB24', 5: 'H.264', 6: 'H.265', 7: 'H.265 Main 10'}
PLANAR = (5, 6, 7)
HEADER = struct.Struct('<4sIIIIIIQQ')
ENTRY = struct.Struct('<QQI')
UNSUPPORTED = '视频无法读取。请检查编码和轨道。H.265 暂限 8 / 10 位逐行 4:2:0，切片需按整行排列。'


@dataclass(frozen=True)
class Info:
    width: int
    height: int
    codec: int
    rate: int
    channels: int
    count: int
    scale: int
    duration: int
    aac: bool = False
    ac3: bool = False

    @property
    def frames(self):
        return (self.duration*self.rate + self.scale-1)//self.scale

    @property
    def picture_bytes(self):
        # --frames carries packed Y, U, V with 1 or 2 bytes per sample.
        return self.width*self.height*3 // (1 if self.codec == 7 else 2)

    @classmethod
    def parse(cls, raw):
        if len(raw) != HEADER.size:
            raise ValueError(UNSUPPORTED)
        magic, w, h, codec, rate, channels, count, scale, duration = HEADER.unpack(raw)
        if (magic not in (b'RPV1', b'RPV2', b'RPV3') or not 0 < w <= 4096 or not 0 < h <= 2160 or codec not in CODECS
                or (codec in PLANAR and (w % 2 or h % 2)) or (magic != b'RPV1' and not channels)
                or (magic == b'RPV3' and (rate not in (32000, 44100, 48000) or codec not in PLANAR))
                or not 8000 <= rate <= 96000 or channels > (6 if magic == b'RPV3' else 2) or not 0 < count <= 500000
                or not scale or not duration or duration * rate > 0xffffffff * scale):
            raise ValueError(UNSUPPORTED)
        return cls(w, h, codec, rate, channels, count, scale, duration, magic == b'RPV2', magic == b'RPV3')


def yuv420_image(raw, width, height):
    """Limited-range BT.601, planar I420. Pillow performs only the final color conversion."""
    from threading import Lock
    from .color import draw_ranges

    n = width * height
    if width <= 0 or height <= 0 or width % 2 or height % 2 or len(raw) != n * 3 // 2:
        raise ValueError('YUV 画面长度错误')
    data = memoryview(raw)
    out = Image.new('RGB', (width, height), None)
    lock = Lock()

    def strip(top, rows):
        size = width, rows
        start = top*width
        y = Image.frombuffer('L', size, data[start:], 'raw', 'L', 0, 1).point(_LUMA)
        chroma = []
        for base in (n, n+n//4):
            plane = Image.frombuffer('L', (width//2, size[1]//2),
                                     data[base+start//4:], 'raw', 'L', 0, 1)
            chroma.append(plane.point(_CHROMA).resize(size, Image.Resampling.NEAREST))
        return Image.merge('YCbCr', (y, *chroma)).convert('RGB')

    def draw(begin, stop):
        # Keep strip edges on chroma boundaries for exact nearest-neighbour expansion.
        for top in range(2*begin, 2*stop, 128):
            rgb = strip(top, min(128, 2*stop-top))
            with lock:
                out.paste(rgb, (0, top))

    draw_ranges(draw, width, height)
    return out


_LUMA = [max(0, min(255, round((v-16)*255/219))) for v in range(256)]
_CHROMA = [max(0, min(255, round((v-128)*255/224+128))) for v in range(256)]


def yuv420p10_image(raw, width, height):
    """Untagged, low 10 bits of little-endian words."""
    return color_image(raw, width, height, 10)


_DISPLAY_QUERY = 0xfffffffc
_AHEAD_QUERY = 0xfffffffb
_PREVIEW_QUERY = 0xfffffffa
_LOOK_AHEAD = 1 << 30
_RGB_LINES = 1 << 29
_DISPLAY = struct.Struct('<4BQQ4I')


def _color_label(color):
    if color.transfer in (16, 18):
        return 'PQ → SDR' if color.transfer == 16 else 'HLG → SDR'
    matrix = {1: 'BT.709', 5: 'BT.601', 6: 'BT.601', 9: 'BT.2020'}.get(color.matrix, '')
    return (matrix + (' Full' if color.full else '')).strip()


def _read_payload(proc, index, size_expected, spare=None, padding=0):
    proc.stdin.write(struct.pack('<I', index))
    proc.stdin.flush()
    reply = proc.stdout.read(8)
    if not reply and index in (_AHEAD_QUERY, _PREVIEW_QUERY):
        raise EOFError('播放核心未响应预读查询')
    if len(reply) != 8:
        raise ValueError(f'第 {(index & ~(_LOOK_AHEAD | _RGB_LINES))+1} 帧超出当前视频解码范围或数据不完整')
    number, size = struct.unpack('<II', reply)
    if number != index or size != size_expected:
        raise ValueError('视频画面序号或尺寸错误')
    readinto = getattr(proc.stdout, 'readinto', None)
    if index in (_DISPLAY_QUERY, _AHEAD_QUERY, _PREVIEW_QUERY) or not callable(readinto):
        raw = proc.stdout.read(size)
        if len(raw) != size:
            raise ValueError('视频画面数据不完整')
        return raw + bytes(padding) if padding else raw
    total = size+padding
    raw = spare if isinstance(spare, bytearray) and len(spare) == total else bytearray(total)
    with memoryview(raw)[:size] as data:
        offset = 0
        while offset < size:
            count = readinto(data[offset:])
            if not isinstance(count, int) or not 0 < count <= size-offset:
                raise ValueError('视频画面数据不完整')
            offset += count
    return raw


class AvcReader:
    """One pipe worker, with at most one speculative RGB conversion."""
    @classmethod
    def connect(cls, start, info):
        if info.picture_bytes >= 2*1024*1024:
            try:
                return cls(start(), info, look_ahead=True)
            except EOFError:
                # The old core rejects the new query. Open a fresh frame
                # channel using the existing 36-byte geometry query only.
                pass
        return cls(start(), info)

    def __init__(self, proc, info, *, look_ahead=False):
        self.proc = proc
        self.info = info
        # Query once on this pipe before prefetch starts. Only the worker
        # reads subsequent replies, including after a random access reset.
        try:
            self.look_ahead = look_ahead
            query = _DISPLAY_QUERY
            if look_ahead:
                query = _PREVIEW_QUERY if info.codec == 7 else _AHEAD_QUERY
            meta = _DISPLAY.unpack(_read_payload(proc, query, _DISPLAY.size))
            self.color = Color(*meta[:4])
        except ValueError as error:
            raise ValueError('无法读取视频显示信息，请检查视频或更新播放核心。') from error
        num, den, left, top, right, bottom = meta[4:]
        if (not 0 < num <= 4096*0xffffffff or not 0 < den <= 2160*0xffffffff
                or left+right >= info.width or top+bottom >= info.height):
            raise ValueError('视频显示比例或裁切范围无效')
        self.display_ratio = (num, den)
        self.crop = ((left, top, info.width-right, info.height-bottom)
                     if left or top or right or bottom else None)
        self.color_label = _color_label(self.color)
        # The optional SDR conversion preserves the Main 10 payload size.
        # Wide-gamut SDR and HDR still use the colour-managed path.
        self.rgb_lines = (look_ahead and info.codec == 7 and self.color.primaries != 9
                          and self.color.transfer not in (16, 18))
        # A large initial frame can hide a reference picture's decode while
        # its bytes are being returned. This never queues another pipe read.
        self.warm_start = look_ahead and info.picture_bytes >= 8*1024*1024
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='Rattle frames')
        self.pending = {}
        # Pillow maps each channel using a full 3*width stride, including
        # the last line. Its two unused trailing channels stay local.
        self.padding = 2*info.width if self.rgb_lines else 0
        self.ahead = min(4, 24*1024*1024 // (info.picture_bytes+self.padding))
        # Pillow RGB storage is four bytes/pixel. Cap the extra image at
        # 8 MiB (includes 1080p), keeping larger frames on the demand path.
        self.converter = (ThreadPoolExecutor(max_workers=1, thread_name_prefix='Rattle preview')
                          if info.width*info.height*4 <= 8*1024*1024 else None)
        self.source = self.preview = self.spare = None
        self.worker = self.inflight = None
        self.target = -1

    def close(self):
        if self.worker is not None:
            self.worker.shutdown(wait=True, cancel_futures=True)
            self.inflight = None
        self.source = self.spare = None
        self.pool.shutdown(wait=True, cancel_futures=True)
        if self.converter:
            self.converter.shutdown(wait=True, cancel_futures=True)
        self.preview = None
        self.pending.clear()

    def settle(self, index=-1):
        # picture() owns the reader while in flight. Drain it before a seek
        # or pause can change the request window or recycle a raw buffer.
        job, self.inflight = self.inflight, None
        if job is not None:
            if self.target == index:
                return job.result()
            if not job.cancel():
                job.exception()  # An abandoned speculative frame is not due.

    def idle(self, index=-1):
        image = self.settle(index)
        self.source = self.spare = None
        self._trim(0, 0)
        if self.preview is not None and self.preview.done():
            self.preview = None
        return image

    def advance(self, due, shown):
        # Full-resolution images above the preview budget have no separate
        # speculative RGB conversion. Move their ordinary picture() call
        # off the device thread. At most one image can wait for its PTS.
        ready = None
        if self.inflight is not None and self.target <= due and self.inflight.done():
            shown = self.target
            ready = shown, self.settle(shown)
        target = max(shown+1, due)
        if self.inflight is None and target < self.info.count:
            if self.worker is None:
                self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='Rattle display')
            self.target = target
            self.inflight = self.worker.submit(self.picture, target, True)
        return ready

    def _request(self, index, playing=False):
        if index not in self.pending:
            spare, self.spare = self.spare, None
            # Keep random access and small pictures synchronous. On a large
            # transfer the core can reconstruct another coded picture while
            # this one travels across the WSL pipe. The reply echoes the flag.
            hint = self.look_ahead and (playing or (self.warm_start and index == 0))
            self.warm_start = False
            command = index | _LOOK_AHEAD if hint else index
            if self.rgb_lines:
                command |= _RGB_LINES
            self.pending[index] = self.pool.submit(_read_payload, self.proc, command,
                                                   self.info.picture_bytes, spare, self.padding)

    def _trim(self, first, stop):
        for old in list(self.pending):
            if old < first or old >= stop:
                self.pending.pop(old).cancel()

    def picture(self, index, playing):
        # A seek may abandon a read already in progress. The single worker
        # drains its reply before sending the new index, never mixing replies.
        stop = min(self.info.count, index + 1 + (self.ahead if playing else 0))
        self._trim(index, stop)
        self._request(index, playing)
        source = self.pending.pop(index)
        if source is self.source:
            try:
                rgb = self.preview.result()
                raw = source.result()
            finally:
                self.source = self.preview = None
        else:
            # Invalidate by request identity, even when seeking back to the
            # same frame number. Never wait for a discarded conversion.
            self.source = None
            if self.preview is not None and self.preview.done():
                self.preview = None
            raw = source.result()
            if playing:
                self._fill(index)
            rgb = self._convert(raw)
        # Only this thread recycles a consumed frame. After a backward seek
        # a discarded preview can still be converting this very same source.
        reusable = playing and index+1 < self.info.count and self.preview is None
        self.spare = raw if reusable and isinstance(raw, bytearray) else None
        if playing:
            self.prefetch(index)
        # Crop RGB after chroma expansion so odd edges do not shift the U/V grid.
        return rgb.crop(self.crop) if self.crop else rgb

    def _convert(self, raw):
        info = self.info
        if self.rgb_lines:
            w, h = info.width, info.height
            with memoryview(raw) as data:
                channels = [Image.frombuffer('L', (w, h), data[i*w:], 'raw', 'L', w*3, 1)
                            for i in range(3)]
                return Image.merge('RGB', channels)
        if info.codec != 7 and self.color == Color():
            return yuv420_image(raw, info.width, info.height)
        return color_image(raw, info.width, info.height, 10 if info.codec == 7 else 8, self.color)

    def _preview(self, source):
        raw = source.result()
        if source is self.source:
            rgb = self._convert(raw)
            if source is self.source:
                return rgb

    def _fill(self, index):
        ahead = self.ahead
        if self.source is not self.pending.get(index+1):
            self.source = None
        if self.preview is not None and self.source is None:
            if self.preview.done():
                self.preview = None
            else:
                # A skipped conversion can still hold one raw frame.
                ahead -= 1
        stop = min(index+1+ahead, self.info.count)
        # A backward seek may leave a previously queued frame just beyond
        # the reduced window. Evict it before requesting the missing frames.
        self._trim(index+1, stop)
        for future in range(index+1, stop):
            self._request(future, True)

    def prefetch(self, index):
        self._fill(index)
        if self.converter and self.preview is None and index+1 in self.pending:
            self.source = self.pending[index+1]
            self.preview = self.converter.submit(self._preview, self.source)


def probe(path):
    from .transport import ROOT, _command, _linux_path
    try:
        result = subprocess.run(_command('probe', _linux_path(path)), cwd=ROOT,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW, timeout=25)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        raise ValueError('无法检测视频，请检查 Ubuntu、磁盘和播放核心。') from error
    if result.returncode:
        raise ValueError(UNSUPPORTED)
    return Info.parse(result.stdout)


class Presentation:
    def __init__(self, pipe, stream):
        self.info = info = Info.parse(pipe.read(HEADER.size))
        self.stream = stream
        self.decoder = None
        size = os.fstat(stream.fileno()).st_size
        self.pts, self.offsets, self.sizes = array('Q'), array('Q'), array('I')
        data = pipe.read(ENTRY.size * info.count)
        if len(data) != ENTRY.size * info.count:
            raise ValueError('视频索引不完整')
        for pts, offset, length in ENTRY.iter_unpack(data):
            if (not 0 < length <= 32*1024*1024 or offset+length > size or pts >= info.duration
                    or (pts <= self.pts[-1] if self.pts else pts != 0)):
                raise ValueError('无效的视频帧范围或时间戳')
            self.pts.append(pts)
            self.offsets.append(offset)
            self.sizes.append(length)
        self.image = None
        self.index = -1
        self.reset(0)

    def reset(self, position):
        if self.decoder is not None:
            self.decoder.idle()
            self.index = -1
        self.origin = self.position = position
        self.wall = None

    def _decode(self, index, playing):
        info = self.info
        if info.codec in PLANAR:
            if self.decoder is None:
                raise ValueError('未连接视频解码核心')
            return self.decoder.picture(index, playing)
        self.stream.seek(self.offsets[index])
        data = self.stream.read(self.sizes[index])
        if len(data) != self.sizes[index]:
            raise ValueError('视频数据不完整')
        size = (info.width, info.height)
        if info.codec in (3, 4):
            stride = (info.width * 3 + 3) & ~3
            if len(data) != stride * info.height:
                raise ValueError('RGB24 图像长度错误')
            return Image.frombytes('RGB', size, data, 'raw', 'BGR', stride, -1 if info.codec == 3 else 1)
        kind = 'JPEG' if info.codec == 1 else 'PNG'
        try:
            with Image.open(BytesIO(data), formats=(kind,)) as image:
                if image.size != size or getattr(image, 'is_animated', False):
                    raise ValueError('画面尺寸或图像编码与视频轨不符')
                return image.convert('RGB')
        except (OSError, SyntaxError, Image.DecompressionBombError, OverflowError) as error:
            raise ValueError(f'无法解码第 {index+1} 帧 {kind} 画面') from error

    def present(self, status, device=None, final=False, *, allow_prefetch=True):
        if status.rate != self.info.rate or status.frames != self.info.frames:
            raise ValueError('视频与音频时间基不一致')
        # The core reports the producer cursor, potentially five buffers ahead
        # of the DAC. Choose the latest picture due at the played sample time.
        if final:
            pos = status.frames
        elif device is not None:
            pos = self.origin + device.played_frames() * status.rate // 48000
        elif status.state == 'paused':
            self.wall = None
            pos = self.position
        else:
            now = time.monotonic()
            if self.wall is None:
                self.wall = now - (self.position-self.origin)/status.rate
            pos = self.origin + int((now-self.wall) * status.rate)
        self.position = min(status.position, max(self.position, pos))
        ticks = self.position * self.info.scale // status.rate
        index = bisect_right(self.pts, ticks) - 1
        playing = status.state == 'playing' and not final and allow_prefetch
        if playing and self.index >= 0 and self.decoder is not None and self.decoder.converter is None:
            ready = self.decoder.advance(index, self.index)
            if ready is not None:
                self.index, self.image = ready
        else:
            image = None
            if self.decoder is not None and not playing:
                image = self.decoder.idle(index)
            if index != self.index:
                self.image = image if image is not None else self._decode(index, playing)
                self.index = index
            elif playing and self.decoder is not None:
                self.decoder.prefetch(index)
        return replace(status, image=self.image, video_index=self.index, position=self.position,
                       color_label=self.decoder.color_label if self.decoder else '',
                       display_ratio=self.decoder.display_ratio if self.decoder else None)
