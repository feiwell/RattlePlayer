"""Pixel renderer shared by the desktop and off-screen regression tests."""
from dataclasses import dataclass, field
from functools import lru_cache
from math import ceil, gcd
import numpy as np
from PIL import Image, ImageDraw, ImageOps

from .art import default_art, font, sleeve
from scripts.playlist import MODES

INK = '#f6f3ec'
MUTED = '#a8a6a8'
DIM = '#827f83'
ORANGE = '#ff8153'
LINE = '#343336'
PANEL = '#1c1c20'


def clock(seconds):
    minutes, sec = divmod(max(0, int(seconds)), 60)
    return f'{minutes:02}:{sec:02}'


def format_label(track, selected_codec='', color_label='', display_ratio=None):
    if track.video:
        fps = f'{track.fps:.3f}'.rstrip('0').rstrip('.')
        codec = track.artist.split(' + ', 1)[0]+' + '+selected_codec if selected_codec else track.artist
        color = f'  ·  {color_label}' if color_label else ''
        ratio = ''
        if display_ratio:
            x, y = display_ratio
            if x*track.height != y*track.width:
                g = gcd(x, y)
                ratio = f'  ·  {x//g}:{y//g}' if max(x//g, y//g) < 10000 else f'  ·  {x/y:.3g}:1'
        return f'{track.container}{color}  ·  {codec}  ·  {track.width} × {track.height}{ratio}  ·  {fps} fps'
    if track.container == 'MP3':
        encoding = f'MP3  {track.kbps} kbps' if track.kbps else 'MP3'
    else:
        fmt = 'FLAC' if track.container == 'FLAC' else ('Float' if track.floating else 'PCM')
        encoding = f'{fmt}  {track.bits} bit'
    channels = 'Stereo' if track.channels == 2 else 'Mono'
    return f'{encoding}     /     {track.rate/1000:g} kHz     /     {channels}'


def picture_size(width, height, ratio):
    # The target is always bounded by the viewport. Container metadata may
    # encode a very large ratio and must never be used as allocation sizes.
    x, y = ratio
    if width*y <= height*x:
        return width, max(1, (width*y+x//2)//x)
    return max(1, (height*x+y//2)//y), height


def fit(value, face, width):
    if face.getlength(value) <= width:
        return value
    lo, hi = 0, len(value)
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if face.getlength(value[:mid] + '…') <= width:
            lo = mid
        else:
            hi = mid
    return value[:lo] + '…'


def _caption_lines(text, face, width, limit):
    """Preserve explicit line breaks; wrap CJK and long words by measured width."""
    lines = []
    for paragraph in text.splitlines():
        rest = ' '.join(paragraph.split())
        while rest:
            if len(lines) == limit:
                lines[-1] = fit(lines[-1] + '…', face, width)
                return lines
            end = len(rest)
            if face.getlength(rest) > width:
                lo, hi = 1, end
                while lo < hi:
                    mid = (lo+hi+1)//2
                    if face.getlength(rest[:mid]) <= width:
                        lo = mid
                    else:
                        hi = mid-1
                end = lo
                if end < len(rest) and all(c.isascii() and c.isalnum() for c in rest[end-1:end+1]):
                    space = rest.rfind(' ', 0, end)
                    if space > 0:
                        end = space
            lines.append(rest[:end].rstrip())
            rest = rest[end:].lstrip()
    return lines


@lru_cache(maxsize=4)
def _caption_layer(text, width, height, size):
    # Cache the tight glyph rectangle, never the underlying video or a whole frame.
    if width < 48 or height < 36:
        return None
    face = font(size, True)
    stroke = max(2, round(size/15))
    limit = max(1, min(4, height//(size*3)))
    lines = _caption_lines(text, face, int(width*.9)-2*stroke, limit)
    if not lines:
        return None
    value = '\n'.join(lines)
    style = dict(font=face, align='center', spacing=stroke*2, stroke_width=stroke)
    measure = ImageDraw.Draw(Image.new('L', (1, 1)))
    x, y, right, bottom = measure.multiline_textbbox((0, 0), value, **style)
    layer = Image.new('RGBA', (max(1, min(width, ceil(right-x))), max(1, min(height, ceil(bottom-y)))))
    ImageDraw.Draw(layer).multiline_text((-x, -y), value, fill='white', stroke_fill='black', **style)
    return layer


@lru_cache(maxsize=2)
def backdrop(width, height):
    y, x = np.ogrid[:height, :width]
    glow = np.exp(-(((x/width-.45)*2.8)**2 + ((y/height-.35)*2.4)**2))
    return Image.fromarray(np.stack([20 + glow*37, 20 + glow*15, 23 + glow*8], axis=-1).astype('uint8'))


@lru_cache(maxsize=100)
def icon(name, color, size):
    # Rounded line icons drawn at 4x to keep small transport controls crisp.
    im = Image.new('RGBA', (96, 96))
    d = ImageDraw.Draw(im)
    def line(*pairs):
        p = [(x*4, y*4) for x, y in pairs]
        d.line(p, color, 7, joint='curve')
        for x, y in (p[0], p[-1]):
            d.ellipse((x-3, y-3, x+3, y+3), color)
    if name in ('play', 'next', 'prev'):
        d.polygon([(24, 13), (81 if name == 'play' else 67, 48), (24, 83)], color)
        if name != 'play':
            line((19, 5), (19, 19))
            if name == 'prev':
                im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    elif name == 'pause':
        for x in (22, 56):
            d.rounded_rectangle((x, 16, x+17, 80), 4, color)
    elif name in ('sound', 'mute'):
        line((3, 9), (7, 9), (12, 5), (12, 19), (7, 15), (3, 15), (3, 9))
        if name == 'mute':
            line((16, 10), (21, 15)); line((16, 15), (21, 10))
        else:
            for r in (22, 39):
                d.arc((46-r, 48-r, 46+r, 48+r), -46, 46, color, 7)
    elif name == 'shuffle':
        line((3, 6), (7, 6), (16, 18), (21, 18)); line((18, 15), (21, 18), (18, 21))
        line((3, 18), (7, 18), (10, 14)); line((14, 9), (16, 6), (21, 6)); line((18, 3), (21, 6), (18, 9))
    elif name in ('repeat', 'one'):
        line((3, 11), (3, 8), (5, 6), (20, 6)); line((17, 3), (20, 6), (17, 9))
        line((21, 13), (21, 16), (19, 18), (4, 18)); line((7, 15), (4, 18), (7, 21))
        if name == 'one':
            line((11, 11), (12, 10), (12, 14))
    elif name == 'plus':
        line((5, 12), (19, 12)); line((12, 5), (12, 19))
    elif name == 'remove':
        line((6, 6), (18, 18)); line((18, 6), (6, 18))
    elif name == 'folder':
        line((3, 18), (3, 5), (10, 5), (12, 8), (20, 8), (20, 11))
        line((3, 19), (6, 11), (22, 11), (19, 19), (3, 19))
    elif name == 'mini':
        d.rounded_rectangle((8, 17, 88, 79), 9, outline=color, width=7)
        d.rounded_rectangle((46, 44, 76, 67), 4, color)
    elif name == 'expand':
        line((4, 10), (4, 4), (10, 4)); line((14, 4), (20, 4), (20, 10))
        line((4, 14), (4, 20), (10, 20)); line((14, 20), (20, 20), (20, 14))
    elif name == 'collapse':
        line((4, 9), (9, 9), (9, 4)); line((15, 4), (15, 9), (20, 9))
        line((4, 15), (9, 15), (9, 20)); line((15, 20), (15, 15), (20, 15))
    return im.resize((size, size), Image.Resampling.LANCZOS)


@dataclass
class Model:
    queue: object
    state: str = 'idle'
    volume: int = 65
    muted: bool = False
    progress: float = 0.0
    hover: str = ''
    message: str = ''
    scroll: int = 0
    levels: list = field(default_factory=list)
    mini: bool = False
    show_history: bool = False
    history: list = field(default_factory=list)
    image: Image.Image | None = None
    video_index: int = -1
    fullscreen: bool = False
    controls_visible: bool = True
    caption: str = ''
    subtitle_loaded: bool = False
    subtitle_enabled: bool = True
    track_menu: bool = False
    audio_label: str = ''
    subtitle_label: str = ''
    audio_codec: str = ''
    color_label: str = ''
    display_ratio: tuple[int, int] | None = None


class View:
    def __init__(self):
        self.cover = None
        self._record = None
        self._thumb = None
        self.hits = {}
        self.rows = 1
        self.queue_left = 0

    def hit(self, x, y):
        for name, (x0, y0, x1, y1) in reversed(self.hits.items()):
            if x0 <= x <= x1 and y0 <= y <= y1:
                return name
        return ''

    def fraction(self, name, x):
        left, _, right, _ = self.hits[name]
        return max(0, min(1, (x-left)/(right-left)))

    def render(self, model, w, h):
        q = model.queue
        track = q.path if q.order else None
        active = model.state == 'playing'
        video = bool(track and track.video)
        fullscreen = model.fullscreen and video and not model.mini
        split = w if model.mini or fullscreen else w - max(330, min(410, int(w*.33)))
        self.queue_left = split
        bottom = h if model.mini else h - 128
        cx = split // 2
        frame = model.image
        fills_screen = (fullscreen and frame is not None and frame.mode == 'RGB'
                        and picture_size(w, h, model.display_ratio or frame.size) == (w, h))
        if fills_screen:
            # Draw overlays on a private snapshot, never on the decoder's frame.
            im = frame.copy() if frame.size == (w, h) else frame.resize((w, h), Image.Resampling.BILINEAR)
            im.info.clear()
        else:
            im = Image.new('RGB', (w, h), 'black' if fullscreen else '#151518')
        if not video:
            im.paste(backdrop(split, bottom))
        d = ImageDraw.Draw(im)
        self.hits.clear()
        def label(x, y, value, px=14, color=INK, bold=False, anchor='lm', latin=False, limit=None):
            face = font(px, bold, latin)
            if limit:
                value = fit(value, face, limit)
            d.text((x, y), value, color, font=face, anchor=anchor)
        def symbol(name, x, y, color=INK, size=22):
            pic = icon(name, color, size)
            im.paste(pic, (x-size//2, y-size//2), pic)
        def button(action, name, x, y, color=INK, size=22):
            self.hits[action] = (x-19, y-19, x+19, y+19)
            if model.hover == action:
                d.ellipse(self.hits[action], '#39383b')
            symbol(name, x, y, color, size)
        def slider(key, left, right, y, fraction, color):
            self.hits[key] = (left, y-13, right, y+13)
            x = left + round((right-left)*fraction)
            d.rounded_rectangle((left, y-2, right, y+2), 2, '#444347')
            if x > left+3:
                d.rounded_rectangle((left, y-2, x, y+2), 2, color)
            r = 7 if model.hover == key else 5
            d.ellipse((x-r, y-r, x+r, y+r), fill=color)

        def subtitle_buttons(x, y):
            enabled = model.subtitle_loaded and model.subtitle_enabled
            if fullscreen:
                d.rounded_rectangle((x-21, y-21, x+63, y+21), 21, '#151518')
            self.hits['subtitles'] = (x-19, y-19, x+19, y+19)
            if model.hover == 'subtitles':
                d.ellipse(self.hits['subtitles'], '#39383b')
            color = ORANGE if enabled else (INK if model.subtitle_loaded else MUTED)
            d.rounded_rectangle((x-14, y-10, x+14, y+10), 5, ORANGE if enabled else None, color, 2)
            label(x, y-1, 'CC', 13, '#231814' if enabled else color, True, 'mm', True)
            button('load_subtitles', 'folder', x+42, y, INK if model.hover == 'load_subtitles' else MUTED, 22)

        def track_button(right, y):
            # The two track names come from media metadata. Keep each to one
            # line and share the space so one long name cannot hide the other.
            width = min(222, split//3)
            left = right-width
            self.hits['tracks'] = (left, y-26, right, y+26)
            hover = model.hover == 'tracks'
            d.rounded_rectangle(self.hits['tracks'], 12, '#392a26' if hover else '#222226',
                                ORANGE if hover else '#414145')
            audio = ' '.join(model.audio_label[:256].split())
            sub = ' '.join(model.subtitle_label[:256].split()) if model.subtitle_enabled else '字幕关'
            title_y = y-10 if audio or sub else y
            label(left+14, title_y, '音轨与字幕', 14, ORANGE if hover else INK, True)
            d.line([(right-26, title_y-2), (right-21, title_y+3), (right-16, title_y-2)],
                   ORANGE if hover else MUTED, 2)
            if audio and sub:
                face = font(12)
                avail = width-40
                audio_width = max(avail//2, avail-ceil(face.getlength(sub)))
                audio = fit(audio, face, audio_width)
                sub = fit(sub, face, avail-ceil(face.getlength(audio)))
            label(left+14, y+10, '  ·  '.join(s for s in (audio, sub) if s), 12, MUTED, limit=width-26)
            return left

        note = model.message or {
            'repeat': MODES[q.mode], 'shuffle': '随机播放' + ('已开' if q.shuffle else '已关'),
            'mini': '迷你模式  ·  Ctrl+M', 'fullscreen': '退出全屏  ·  Esc' if fullscreen else '全屏播放  ·  F',
            'subtitles': '字幕显隐  ·  V      选择字幕  ·  Ctrl+T' if model.subtitle_loaded else '加载外挂字幕  ·  Ctrl+T',
            'load_subtitles': '选择 SRT / ASS 外挂字幕  ·  Ctrl+T',
            'tracks': 'A  切换音轨       T  切换字幕轨',
        }.get(model.hover)

        def picture(left, top, width, height, controls=False):
            # Size the video and caption area using the display aspect ratio.
            if not fills_screen:
                d.rectangle((left, top, left+width-1, top+height-1), 'black')
            source = model.image
            if source is None:
                if not model.mini:
                    label(left+width//2, top+height//2,
                          '视频不可用' if model.state == 'error' else '正在载入画面…',
                          15, MUTED, anchor='mm')
                return
            if fills_screen:
                target, x, y = im.size, 0, 0
            else:
                target = picture_size(width, height, model.display_ratio or source.size)
                if target != source.size:
                    source = source.resize(target, Image.Resampling.BILINEAR)
                x, y = left+(width-target[0])//2, top+(height-target[1])//2
                im.paste(source, (x, y))
            if model.caption and model.subtitle_enabled and not model.mini:
                end = y + target[1]
                if controls:
                    end = min(end, bottom - (60 if note else 0))
                end -= max(6, target[1]//22)
                text = model.caption if len(model.caption) <= 1024 else model.caption[:1023] + '…'
                size = max(17, min(76, round(target[1]*.052), round(target[0]*.055)))
                layer = _caption_layer(text, target[0], end-y, size)
                if layer is not None:
                    im.paste(layer, (x+(target[0]-layer.width)//2, end-layer.height), layer)

        def transport():
            d.line((0, bottom, w, bottom), LINE)
            label(30, bottom+26, clock(model.progress*duration), 14, MUTED, latin=True)
            label(w-30, bottom+26, clock(duration), 14, MUTED, anchor='rm', latin=True)
            slider('seek', 90, w-90, bottom+27, model.progress, ORANGE)
            center, y = w//2, bottom+79
            if fullscreen:
                label(31, y-10, track.title, 15, INK, True, limit=max(80, center-204))
                label(31, y+13, format_label(track, model.audio_codec, model.color_label, model.display_ratio), 13, MUTED, latin=True, limit=max(80, center-204))
            else:
                label(31, y-10, '音频输出', 12, DIM)
                label(31, y+12, '无音轨' if video and not track.channels else '48 kHz  /  16 bit  /  Stereo',
                      13, MUTED, True, latin=not (video and not track.channels))
            button('shuffle', 'shuffle', center-137, y, ORANGE if q.shuffle else MUTED, 21)
            button('prev', 'prev', center-74, y, INK, 25)
            self.hits['toggle'] = (center-30, y-30, center+30, y+30)
            d.ellipse(self.hits['toggle'], '#ffa07c' if model.hover == 'toggle' else ORANGE)
            symbol('pause' if active else 'play', center, y, '#231814', 29)
            button('next', 'next', center+74, y, INK, 25)
            button('repeat', 'one' if q.mode==2 else 'repeat', center+137, y, ORANGE if q.mode else MUTED, 22)
            button('mute', 'mute' if model.muted or not model.volume else 'sound', w-216, y, MUTED, 22)
            slider('volume', w-191, w-85, y, model.volume/100, DIM if model.muted else INK)
            label(w-29, y, f'{model.volume}%', 14, MUTED, anchor='rm', latin=True)
            if note and (fullscreen or 'tracks' not in self.hits):
                d.rounded_rectangle((cx-225, bottom-54, cx+225, bottom-8), 12, '#3b302d')
                label(cx, bottom-31, note, 14, '#ffd5bf', anchor='mm', limit=425)

        duration = track.seconds if track else 0
        if fullscreen:
            show = model.controls_visible or not active or model.message
            picture(0, 0, w, h, show)
            self.hits['picture'] = (0, 0, w-1, (bottom if show else h)-1)
            if show:
                d.rectangle((0, bottom, w, h), '#151518')
                if model.track_menu:
                    track_button(w-168, 39)
                subtitle_buttons(w-135, 39)
                d.ellipse((w-66, 18, w-24, 60), '#151518')
                button('fullscreen', 'collapse', w-45, 39, INK, 22)
                transport()
            return im
        if model.mini:
            if video:
                picture(17, 15, 98, 98)
            elif self._thumb is None or self._thumb[0] is not self.cover:
                source = self.cover if self.cover is not None else default_art()
                thumb = ImageOps.fit(source, (98, 98), Image.Resampling.LANCZOS)
                mask = Image.new('L', thumb.size)
                ImageDraw.Draw(mask).rounded_rectangle((0, 0, 97, 97), 9, fill=255)
                self._thumb = self.cover, thumb, mask
            if not video:
                im.paste(self._thumb[1], (17, 15), self._thumb[2])
            self.hits['open'] = (17, 15, 115, 113)
            label(134, 28, track.title if track else '添加本地媒体', 18, INK, True, limit=w-200)
            button('mini', 'expand', w-29, 28, MUTED, 19)
            sub = (track.artist or f'{track.container}  ·  {track.rate/1000:g} kHz') if track else '点击封面选择音频或视频'
            if video:
                sub = format_label(track, model.audio_codec, model.color_label, model.display_ratio)
            label(134, 55, model.message or sub, 13, ORANGE if model.message else MUTED, limit=w-155)
            button('prev', 'prev', 148, 94, INK, 20)
            self.hits['toggle'] = (174, 73, 216, 115)
            d.ellipse(self.hits['toggle'], '#ffa07c' if model.hover == 'toggle' else ORANGE)
            symbol('pause' if active else 'play', 195, 94, '#231814', 22)
            button('next', 'next', 242, 94, INK, 20)
            button('mute', 'mute' if model.muted or not model.volume else 'sound', w-184, 94, MUTED, 21)
            slider('volume', w-158, w-70, 94, model.volume/100, DIM if model.muted else INK)
            label(w-18, 94, f'{model.volume}%', 13, MUTED, anchor='rm', latin=True)
            label(17, 135, clock(model.progress*duration), 13, MUTED, latin=True)
            slider('seek', 76, w-76, 135, model.progress, ORANGE)
            label(w-17, 135, clock(duration), 13, MUTED, anchor='rm', latin=True)
            return im

        # Record and typographic lock-up.
        for i, height in enumerate((10, 19, 29, 19, 12)):
            x = 32 + 6*i
            d.rounded_rectangle((x, 36-height//2, x+3, 36+height//2), 2, ORANGE)
        label(71, 35, 'RattlePlayer', 22, INK, True, latin=True)
        state = {'idle': '准备就绪', 'loading': '正在载入', 'playing': '正在播放',
                 'paused': '已暂停', 'ended': '播放结束', 'error': '播放失败'}[model.state]
        status_x = split - (198 if video else 66)
        d.ellipse((status_x-74, 33, status_x-68, 39), ORANGE if active else DIM)
        label(status_x, 35, state, 13, MUTED, anchor='rm')
        button('mini', 'mini', split-32, 36, MUTED, 21)
        if video:
            subtitle_buttons(split-162, 36)
            button('fullscreen', 'expand', split-76, 36, INK, 21)
            picture(0, 72, split, bottom-161)
            self.hits['picture'] = (0, 72, split-1, bottom-90)
            info_end = track_button(split-24, bottom-44)-16 if model.track_menu else split-30
            label(30, bottom-57, track.title, 20, INK, True, limit=info_end-30)
            if model.track_menu and note:
                # Use the format line for hints so neither the selector nor title is obscured.
                label(30, bottom-28, note, 14, '#ffd5bf', limit=info_end-30)
            else:
                label(30, bottom-28, format_label(track, model.audio_codec, model.color_label, model.display_ratio), 14, '#d5977b', True, latin=True, limit=info_end-30)
        else:
            side = max(140, min(int(split*.5), bottom-250, 460))
            if self._record is None or self._record[0] is not self.cover or self._record[1] != side:
                self._record = self.cover, side, sleeve(self.cover, side)
            art = self._record[2]
            top = (bottom - side - 250)//2 + 77
            im.paste(art, (cx-art.width//2, top-40), art)
            ty = top + side + 41
            label(cx, ty, track.title if track else '选择本地媒体', 27, INK, True, 'mm', limit=split-72)
            subtitle = '拖入音频或视频文件，或点击右侧「添加媒体」'
            if track:
                subtitle = '  ·  '.join(v for v in (track.artist, track.album) if v) or track.path.parent.name
            label(cx, ty+38, subtitle, 15, MUTED, anchor='mm', limit=split-60)
            if track:
                label(cx, ty+67, format_label(track), 13, '#d5977b', True, 'mm', True)
            # A quiet baseline when paused or silent. No decorative animation.
            bars = model.levels if len(model.levels) else [0]*42
            pitch = min(9, (split-100)//len(bars))
            for i, level in enumerate(bars):
                x = cx + int((i-len(bars)/2)*pitch)
                y = bottom-21
                d.rounded_rectangle((x, y-int(level*33)-3, x+pitch-4, y), 2, ORANGE if level > .02 else '#614136')

        # Queue. Controls on the selected row stay available during playback.
        d.rectangle((split, 0, w, bottom), PANEL)
        d.line((split, 0, split, bottom), LINE)
        history = model.show_history
        total = len(model.history) if history else len(q.order)
        for action, name, x in [('queue', '播放列表', split+22), ('history', '最近播放', split+109)]:
            selected = history == (action == 'history')
            self.hits[action] = (x-6, 15, x+74, 58)
            label(x, 36, name, 16, INK if selected or model.hover == action else MUTED, selected)
            if selected:
                d.rounded_rectangle((x, 58, x+63, 60), 1, ORANGE)
        self.hits['open'] = (w-139, 18, w-22, 55)
        d.rounded_rectangle(self.hits['open'], 18, '#ffa07c' if model.hover == 'open' else ORANGE)
        symbol('plus', w-117, 36, '#2a1913', 19)
        label(w-101, 36, '添加媒体', 14, '#2a1913', True)
        d.line((split+22, 72, w-22, 72), LINE)
        self.rows = max(1, (bottom-126)//62)
        model.scroll = max(0, min(model.scroll, total-self.rows))
        if not total:
            mid = (split + w)//2
            cy = bottom//2
            d.ellipse((mid-31, cy-53, mid+31, cy+9), '#2b2a2e')
            symbol('folder', mid, cy-22, MUTED, 29)
            label(mid, cy+36, '还没有播放记录' if history else '列表还是空的', 16, INK, True, 'mm')
            label(mid, cy+65, '最近播放的媒体会出现在这里' if history else '可一次添加多个音频或视频文件', 13, MUTED, anchor='mm')
            self.hits['empty'] = (split+20, cy-65, w-20, cy+85)
        for row in range(model.scroll, min(total, model.scroll+self.rows)):
            item = model.history[row] if history else q.paths[q.order[row]]
            y = 111 + (row-model.scroll)*62
            key, remove = (f'recent:{row}', f'forget:{row}') if history else (f'row:{row}', f'remove:{row}')
            selected = not history and row == q.index
            hover = model.hover in (key, remove)
            self.hits[key] = (split+12, y-28, w-12, y+28)
            if selected or hover:
                d.rounded_rectangle(self.hits[key], 10, '#392a26' if selected else '#27272c')
            if selected:
                symbol('pause' if active else 'play', split+37, y, ORANGE, 16)
            else:
                label(split+37, y, f'{row+1:02}', 13, DIM, anchor='mm', latin=True)
            label(split+60, y-10, item.title, 15, ORANGE if selected else INK, True, limit=w-split-145)
            if history:
                subtitle = f'从 {clock(item.frame/item.rate)} 继续' if item.frame else '从头播放'
            elif item.video:
                subtitle = f'{item.container}   /   {item.artist}   /   {item.height}p'
            else:
                subtitle = item.artist or f'{item.container}   /   {item.rate/1000:g} kHz'
            label(split+60, y+12, subtitle, 12, MUTED, limit=w-split-145)
            if hover:
                button(remove, 'remove', w-47, y, MUTED, 17)
            elif history:
                symbol('play', w-47, y, MUTED, 15)
            else:
                label(w-26, y, clock(item.seconds), 13, MUTED, anchor='rm', latin=True)
        if total > self.rows:
            height = bottom-130
            length = max(7, height*self.rows//total)
            a = 82 + (height-length)*model.scroll//(total-self.rows)
            d.rounded_rectangle((w-7, a, w-4, a+length), 1, '#58565c')
        summary = f'本地记录   ·   {total} 项' if history else f'共 {total} 项   ·   {clock(sum(t.seconds for t in q.paths))}'
        label(split+24, bottom-26, summary, 13, MUTED)
        if total:
            clear = 'clear_history' if history else 'clear'
            self.hits[clear] = (w-98, bottom-43, w-15, bottom-8)
            label(w-24, bottom-26, '清空历史' if history else '清空列表', 13, ORANGE if model.hover == clear else MUTED, anchor='rm')

        transport()
        return im
