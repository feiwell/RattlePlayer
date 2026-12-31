"""Windows player window. No file decoding or audio device work on the UI thread."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import SimpleQueue
import time
import tkinter as tk
from tkinter import filedialog
from PIL import ImageTk

from scripts.playlist import Playlist, MODES
from . import drop, subtitles, video, tracks as track_directory
from .art import Spectrum, default_art
from .media import SUFFIXES, inspect_track, cover_image
from .session import Mark, Session
from .transport import Transport
from .view import View, Model


def scan(paths):
    items, errors = [], []
    for name in paths:
        path = Path(name)
        try:
            if path.suffix.lower() not in SUFFIXES:
                raise ValueError('请选择 WAV / FLAC / MP3 或 AVI / MOV / MP4 / M4V / MKV')
            items.append(inspect_track(path))
        except (ValueError, OSError) as error:
            errors.append(str(error))
    return items, errors


def scan_with_subtitles(paths, sidecars):
    items, errors = scan(paths)
    videos = [item.path for item in items if item.video]
    attachments = {}
    if len(sidecars) == 1 and len(videos) == 1:
        attachments[videos[0]] = sidecars[0]
    elif sidecars:
        # For a batch, normal per-file discovery handles adjacent same-stem
        # captions. Do not guess which video a differently named file belongs to.
        candidates = {path.with_suffix(ext) for path in videos for ext in subtitles.SUFFIXES}
        for path in sidecars:
            if path.resolve() not in candidates:
                errors.append('批量添加时请使用与视频同名的字幕，或单独拖入字幕')
    return items, errors, attachments


class Player:
    def __init__(self, root, transport=None, session_path=None, restore=True):
        self.root = root
        self.transport = transport or Transport()
        self.jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix='metadata')
        self.results = SimpleQueue()
        self.generation = 0
        self.subtitle_request = 0
        self.subtitle_paths = {}
        self.timeline = None
        self.catalog = None
        self.track_request = 0
        self.audio_number = self.subtitle_number = 0
        self.external = None
        self.session_path = session_path
        self.session = Session.read(session_path) if session_path else Session()
        self.restoring = bool(restore and self.session.paths)
        self.save_after = None
        self.frame = 0
        self.played = False
        self.full_size = '1100x720'
        self.is_zoomed = False
        self.queue = Playlist([])
        self.queue.mode, self.queue.shuffle = self.session.mode, self.session.shuffle
        self.model = Model(self.queue, volume=self.session.volume, muted=self.session.muted,
                           history=self.session.history)
        self.view = View()
        self.spectrum = Spectrum()
        self.drag = ''
        self.paused = False
        self.dirty = True
        self.notice_until = 0
        self.controls_until = 0
        self.photo = None
        self.last = None
        root.title('RattlePlayer')
        root.minsize(890, 610)
        root.geometry(self.full_size)
        root.configure(bg='#151518')
        self.badge = ImageTk.PhotoImage(default_art().resize((64, 64)), master=root)
        root.iconphoto(True, self.badge)
        self.canvas = tk.Canvas(root, bg='#151518', highlightthickness=0)
        self.canvas.pack(fill='both', expand=True)
        self.image_id = self.canvas.create_image(0, 0, anchor='nw')
        self.canvas.bind('<Configure>', self.resize)
        self.canvas.bind('<Motion>', self.motion)
        self.canvas.bind('<Leave>', self.leave)
        self.canvas.bind('<Button-1>', self.press)
        self.canvas.bind('<B1-Motion>', self.motion)
        self.canvas.bind('<ButtonRelease-1>', self.release)
        self.canvas.bind('<MouseWheel>', self.scroll)
        root.bind('<KeyPress>', self.key)
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.bind_drop()
        if self.restoring:
            self.submit('restore', self.generation, self.session.restore)
        self.timer = root.after(0, self.tick)

    def bind_drop(self):
        try:
            self.disconnect = drop.enable(self.root, self.add)
        except OSError:
            self.disconnect = None
            self.notice('拖放不可用，请点击「添加媒体」')

    def changed(self):
        if self.save_after is None:
            self.save_after = time.monotonic() + 5

    def save(self):
        self.save_after = None
        if not self.session_path:
            return
        s = self.session
        s.volume, s.muted = self.model.volume, self.model.muted
        if not self.restoring:
            s.capture(self.queue, self.frame)
        try:
            s.save(self.session_path)
        except OSError:
            self.notice('无法保存播放记录，请检查本地目录权限')

    def mini(self):
        m = self.model
        if m.fullscreen:
            self.fullscreen(False)
        self.drag = m.hover = ''
        # Changing Tk's resizable flags replaces the Windows wrapper HWND.
        if self.disconnect:
            self.disconnect()
        if not m.mini:
            self.is_zoomed = self.root.state() == 'zoomed'
            if self.is_zoomed:
                self.root.state('normal')
            else:
                self.full_size = f'{max(890, self.root.winfo_width())}x{max(610, self.root.winfo_height())}'
            self.root.minsize(480, 158)
            self.root.geometry('520x158')
            self.root.resizable(False, False)
        else:
            self.root.resizable(True, True)
            self.root.minsize(890, 610)
            self.root.geometry(self.full_size)
            if self.is_zoomed:
                self.root.state('zoomed')
        m.mini = not m.mini
        self.bind_drop()
        self.view.hits.clear()
        self.dirty = True

    def fullscreen(self, enabled):
        m = self.model
        if enabled == m.fullscreen or (enabled and not (self.queue.order and self.queue.path.video)):
            return
        if m.mini:
            self.mini()
        self.drag = m.hover = ''
        if self.disconnect:
            self.disconnect()
        self.root.attributes('-fullscreen', enabled)
        m.fullscreen = enabled
        m.controls_visible = True
        self.controls_until = time.monotonic() + 2.5
        self.canvas.configure(cursor='')
        self.bind_drop()
        self.view.hits.clear()
        self.dirty = True

    def resize(self, event):
        self.dirty = True

    def notice(self, text):
        self.notice_until = time.monotonic() + 3.5
        self.model.message = text
        self.dirty = True

    def choose(self):
        paths = filedialog.askopenfilenames(parent=self.root, title='添加本地媒体',
                                             filetypes=[('本地媒体', ' '.join('*' + ext for ext in SUFFIXES)),
                                                        ('视频', ' '.join('*' + ext for ext in video.SUFFIXES)),
                                                        ('MP3 音频', '*.mp3'), ('FLAC 音频', '*.flac'),
                                                        ('WAV 音频', '*.wav *.wave')])
        if paths:
            self.add(paths)

    def submit(self, kind, token, fn, *args):
        job = self.jobs.submit(fn, *args)
        # The worker must not own the last reference to Tk via the Player.
        results = self.results
        job.add_done_callback(lambda f: results.put((kind, token, f)))

    def add(self, paths):
        media, sidecars = [], []
        for name in paths:
            path = Path(name)
            (sidecars if path.suffix.lower() in subtitles.SUFFIXES else media).append(path)
        if not media:
            if len(sidecars) == 1:
                self.load_subtitles(sidecars[0])
            elif sidecars:
                self.notice('请一次选择一份外挂字幕')
            return
        # A file dropped together with one video belongs to that video, not
        # to whatever happens to be playing while the metadata job runs.
        self.submit('add', self.generation, scan_with_subtitles, media, sidecars)

    def load_subtitles(self, path=None):
        if not self.queue.order or not self.queue.path.video:
            self.notice('请先打开视频，再选择字幕')
            return
        track = self.queue.path
        if path is None:
            path = filedialog.askopenfilename(parent=self.root, title='选择外挂字幕',
                                              initialdir=str(track.path.parent),
                                              filetypes=[('外挂字幕', '*.srt *.ass')])
            if not path or not self.queue.order or self.queue.path is not track:
                return
        self.subtitle_request += 1
        self.submit('subtitle', (self.subtitle_request, True), subtitles.load, Path(path))

    def reset_subtitles(self):
        self.subtitle_request += 1
        self.timeline = self.external = self.catalog = None
        self.track_request += 1
        self.audio_number = self.subtitle_number = 0
        self.model.track_menu = False
        self.model.audio_label = self.model.subtitle_label = self.model.audio_codec = ''
        self.model.caption = ''
        self.model.subtitle_loaded = False

    def install_catalog(self, catalog, initial_request):
        self.catalog = catalog
        self.audio_number = catalog.default_audio
        m = self.model
        m.track_menu = bool(catalog.audio or catalog.subtitles)
        for a in catalog.audio:
            if a.number == self.audio_number:
                m.audio_label, m.audio_codec = a.label, a.codec_name
        # Same-stem files and an explicit user choice take precedence.
        if self.timeline is None and self.subtitle_request == initial_request:
            preferred = next((s for s in catalog.subtitles if s.default), None)
            if preferred:
                self.select_subtitle(preferred.number, automatic=True)
        self.dirty = True

    def select_audio(self, number):
        if not self.catalog or number == self.audio_number:
            return
        choice = next((a for a in self.catalog.audio if a.number == number), None)
        if choice is None:
            return
        track, m = self.queue.path, self.model
        # Session marks stay in the default track's time base. Convert the
        # current presented sample, not the (ahead-of-device) producer cursor.
        state = self.transport.snapshot()
        if state.rate and state.state in ('paused', 'playing'):
            start = state.position * choice.rate // state.rate
        else:
            start = self.frame * choice.rate // track.rate
        self.audio_number = number
        m.audio_label, m.audio_codec = choice.label, choice.codec_name
        if m.state == 'ended':
            self.paused = True
        m.state = 'loading'
        self.transport.load(track.path, m.volume, m.muted, self.paused,
                            start_frame=start, audio_number=number)
        self.notice('音轨：' + choice.label)

    def select_subtitle(self, number, automatic=False):
        self.subtitle_request += 1
        if not number and self.external:
            self.set_caption_source(self.external, 0, True)
        elif self.catalog:
            self.submit('embedded', (self.subtitle_request, number, automatic),
                        self.catalog.timeline, number)

    def set_caption_source(self, timeline, number, announce):
        m = self.model
        self.timeline = timeline
        self.subtitle_number = number
        m.subtitle_loaded = timeline is not None
        if number:
            m.subtitle_label = next(s.label for s in self.catalog.subtitles if s.number == number)
        else:
            self.external = timeline
            m.subtitle_label = '外挂 · ' + timeline.path.name if timeline else ''
        if announce and timeline:
            m.subtitle_enabled = True
            self.notice('字幕：' + m.subtitle_label)
        self.update_caption()
        self.dirty = True

    def cycle_track(self, audio):
        items = []
        if not audio and self.external:
            items.append(0)
        if self.catalog:
            items.extend(t.number for t in (self.catalog.audio if audio else self.catalog.subtitles))
        if not items:
            self.notice('没有可切换的音轨' if audio else '没有可切换的字幕，按 Ctrl+T 添加')
            return
        current = self.audio_number if audio else self.subtitle_number
        index = (items.index(current)+1) % len(items) if current in items else 0
        if audio:
            if len(items) == 1:
                self.notice('当前只有一条音轨：' + self.model.audio_label)
            else:
                self.select_audio(items[index])
        else:
            self.select_subtitle(items[index])

    def track_menu(self):
        if not self.catalog:
            return
        menu = tk.Menu(self.root, tearoff=False)
        request = self.track_request
        def item(title, selected, fn, *args):
            menu.add_command(label=('✓  ' if selected else '    ')+title,
                             command=lambda: fn(*args) if self.track_request == request else None)
        menu.add_command(label='音轨    A', state='disabled')
        for a in self.catalog.audio:
            item(f'{a.number} · {a.label}  /  {a.rate/1000:g} kHz · {a.channels} 声道',
                 self.audio_number == a.number, self.select_audio, a.number)
        menu.add_separator()
        menu.add_command(label='字幕    T', state='disabled')
        enabled = self.model.subtitle_enabled
        for sub in self.catalog.subtitles:
            item(f'{sub.number} · {sub.label}', enabled and sub.number == self.subtitle_number,
                 self.select_subtitle, sub.number)
        if self.external:
            item('外挂 · '+self.external.path.name, enabled and self.subtitle_number == 0,
                 self.select_subtitle, 0)
        if self.timeline:
            item('隐藏字幕' if enabled else '显示字幕', False, self.act, 'subtitles')
        item('选择外挂字幕…    Ctrl+T', False, self.load_subtitles)
        # A posted menu can outlive tk_popup on some Tk backends. Retire
        # it after the command event, not while a selection is still pending.
        menu.bind('<Unmap>', lambda event: menu.after_idle(menu.destroy))
        menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())

    def update_caption(self):
        m, s = self.model, self.last
        text = ''
        if (self.timeline is not None and m.subtitle_enabled and m.image is not None
                and s and s.rate and s.state in ('playing', 'paused')):
            text = self.timeline.at(s.position * 1000 // s.rate)
        if text != m.caption:
            m.caption = text
            self.dirty = True

    def recent(self, mark, track):
        q = self.queue
        for index, slot in enumerate(q.order):
            if q.paths[slot].path == mark.path:
                q.paths[slot] = track
                q.index = index
                break
        else:
            q.extend([track])
            q.index = q.order.index(len(q.paths)-1)
        self.model.show_history = False
        self.load(start_frame=mark.resume(track))

    def collect(self):
        while not self.results.empty():
            kind, token, job = self.results.get()
            if kind in ('add', 'restore') and token != self.generation:
                continue
            if kind == 'recent' and (token[0] != self.generation or not any(
                    entry.path == token[1].path for entry in self.session.history)):
                continue
            if kind == 'cover' and (not self.queue.order or token is not self.queue.path):
                continue
            if kind in ('subtitle', 'embedded') and token[0] != self.subtitle_request:
                continue
            if kind == 'catalog' and token[0] != self.track_request:
                continue
            if kind == 'restore':
                self.restoring = False
            if job.exception():
                self.notice(str(job.exception()) if isinstance(job.exception(), ValueError)
                            else '读取文件失败，请检查文件和访问权限')
            elif kind == 'subtitle':
                timeline = job.result()
                if token[1] and timeline:
                    self.subtitle_paths[self.queue.path.path] = timeline.path
                self.set_caption_source(timeline, 0, token[1])
            elif kind == 'catalog':
                self.install_catalog(job.result(), token[1])
            elif kind == 'embedded':
                self.set_caption_source(job.result(), token[1], not token[2])
            elif kind == 'restore':
                q, frame, skipped = job.result()
                q.mode, q.shuffle = self.queue.mode, self.queue.shuffle
                self.model.queue = self.queue = q
                if q.order:
                    self.load(paused=True, start_frame=frame)
                if skipped:
                    self.notice(f'恢复列表时跳过 {skipped} 个不可用的文件')
            elif kind == 'recent':
                self.recent(token[1], job.result())
            elif kind == 'cover':
                self.view.cover = job.result()
                self.dirty = True
            else:
                tracks, errors, attachments = job.result()
                self.subtitle_paths.update(attachments)
                initial = not self.queue.order
                self.queue.extend(tracks)
                if tracks:
                    self.model.show_history = False
                    self.changed()
                if initial and tracks:
                    self.load(paused=True)  # Import never starts the speakers.
                if errors:
                    self.notice(f'跳过 {len(errors)} 个文件：{errors[0]}')
                self.dirty = True

    def load(self, paused=False, start_frame=0):
        q, m = self.queue, self.model
        self.frame = start_frame
        self.played = False
        self.changed()
        self.paused = paused
        self.drag = ''
        m.progress = start_frame / max(1, round(q.path.seconds*q.path.rate))
        m.state = 'loading'
        m.message = ''
        m.scroll = min(q.index, max(m.scroll, q.index-self.view.rows+1))
        track = q.path
        self.root.title(f'{track.title}  —  RattlePlayer')
        self.view.cover = None
        m.image, m.video_index = None, -1
        m.color_label = ''
        m.display_ratio = None
        self.reset_subtitles()
        self.spectrum.level.fill(0)
        if track.video:
            override = self.subtitle_paths.get(track.path)
            self.submit('subtitle', (self.subtitle_request, False),
                        subtitles.load if override else subtitles.discover, override or track.path)
            if track.container == 'MKV':
                self.submit('catalog', (self.track_request, self.subtitle_request),
                            track_directory.load, track.path)
        else:
            self.fullscreen(False)
            self.submit('cover', track, cover_image, track)
        self.transport.load(track.path, m.volume, m.muted, paused, start_frame=start_frame)
        self.dirty = True

    def clear(self):
        self.fullscreen(False)
        self.reset_subtitles()
        self.subtitle_paths.clear()
        self.model.image, self.model.video_index = None, -1
        self.model.color_label = ''
        self.model.display_ratio = None
        self.generation += 1
        self.restoring = False
        self.frame = 0
        self.played = False
        self.transport.stop()
        empty = Playlist([])
        empty.mode, empty.shuffle = self.queue.mode, self.queue.shuffle
        self.queue = self.model.queue = empty
        self.model.scroll = self.model.progress = 0
        self.model.state = 'idle'
        self.model.hover = self.model.message = ''
        self.save()
        self.view.cover = None
        self.root.title('RattlePlayer')
        self.drag = ''
        self.paused = False
        self.dirty = True

    def act(self, action):
        q, m = self.queue, self.model
        self.dirty = True
        if action in ('open', 'empty') or (action == 'toggle' and not q.order):
            self.choose()
        elif action == 'mini':
            self.mini()
        elif action == 'fullscreen':
            self.fullscreen(not m.fullscreen)
        elif action == 'tracks':
            self.track_menu()
        elif action in ('audio_track', 'subtitle_track'):
            self.cycle_track(action == 'audio_track')
        elif action in ('load_subtitles', 'subtitles'):
            if action == 'load_subtitles' or self.timeline is None:
                self.load_subtitles()
            else:
                m.subtitle_enabled = not m.subtitle_enabled
                self.update_caption()
                self.notice('字幕已开启' if m.subtitle_enabled else '字幕已关闭')
        elif action in ('history', 'queue'):
            self.fullscreen(False)
            m.show_history = action == 'history'
            m.scroll = 0 if m.show_history else max(0, q.index-self.view.rows+1)
            m.hover = ''
        elif action == 'clear_history':
            m.history.clear()
            m.scroll = 0
            self.save()
            self.notice('已清空最近播放，当前列表不变')
        elif action.startswith('recent:'):
            row = int(action.split(':')[1])
            if row < len(m.history):
                mark = m.history[row]
                self.submit('recent', (self.generation, mark), inspect_track, mark.path)
        elif action.startswith('forget:'):
            row = int(action.split(':')[1])
            if row < len(m.history):
                m.history.pop(row)
                self.save()
        elif action == 'clear':
            self.clear()
        elif action == 'mute':
            m.muted = not m.muted
            self.transport.mute(m.muted)
            self.changed()
        elif action == 'repeat':
            q.mode = (q.mode + 1) % len(MODES)
            self.changed()
            self.notice(MODES[q.mode])
        elif action == 'shuffle':
            q.toggle_shuffle()
            self.changed()
            self.notice('随机播放已开启' if q.shuffle else '随机播放已关闭')
        elif q.order:
            if action in ('toggle', 'picture'):
                if m.state in ('ended', 'error', 'idle'):
                    if m.state == 'ended':
                        q.index = 0
                    self.load()
                else:
                    self.paused = not self.paused
                    self.transport.pause(self.paused)
            elif action in ('prev', 'next'):
                q.advance(b'p' if action == 'prev' else b'n')
                self.load(self.paused)
            elif action.startswith('row:'):
                row = int(action.split(':')[1])
                if row == q.index and m.state not in ('ended', 'error'):
                    self.act('toggle')
                elif row < len(q.order):
                    q.index = row
                    self.load()
            elif action.startswith('remove:'):
                row = int(action.split(':')[1])
                if row >= len(q.order):
                    return
                current = row == q.index
                q.remove(row)
                self.changed()
                if not q.order:
                    self.clear()
                elif current:
                    self.load(m.state != 'playing')

    def set_volume(self, value):
        self.model.volume = max(0, min(100, round(value)))
        self.transport.volume(self.model.volume)
        self.changed()
        self.dirty = True

    def seek(self, fraction):
        if self.queue.order:
            if self.model.state in ('ended', 'error'):
                self.load(paused=True)
            self.model.progress = max(0.0, min(1.0, fraction))
            self.transport.seek(self.model.progress)
            self.dirty = True

    def key(self, event):
        key = event.keysym.lower()
        self.controls_until = time.monotonic() + 2.5
        actions = {'space':'toggle', 'm':'mute', 'n':'next', 'p':'prev', 'r':'repeat', 's':'shuffle',
                   'f':'fullscreen', 'v':'subtitles', 'a':'audio_track', 't':'subtitle_track'}
        if event.state & 4:
            if key == 'o':
                self.choose()
            elif key == 't':
                self.load_subtitles()
            elif key == 'm':
                self.mini()
            elif key in ('h', 'l'):
                if self.model.mini:
                    self.mini()
                self.act('history' if key == 'h' else 'queue')
        elif key == 'escape':
            if self.model.fullscreen:
                self.fullscreen(False)
            elif self.model.mini:
                self.mini()
            else:
                self.act('queue')
        elif key in actions:
            self.act(actions[key])
        elif key in ('up', 'down'):
            self.set_volume(self.model.volume + (5 if key == 'up' else -5))
        elif key in ('left', 'right') and self.queue.order:
            self.seek(self.model.progress + (5 if key == 'right' else -5)/self.queue.path.seconds)
        elif len(key) == 1 and key.isdigit():
            self.seek(int(key)/10)

    def scroll(self, event):
        if event.x >= self.view.queue_left:
            self.model.scroll += -2 if event.delta > 0 else 2
            self.dirty = True

    def press(self, event):
        self.controls_until = time.monotonic() + 2.5
        action = self.view.hit(event.x, event.y)
        if action in ('seek', 'volume'):
            self.drag = action
            self.motion(event)
        elif action:
            self.act(action)

    def motion(self, event):
        self.controls_until = time.monotonic() + 2.5
        action = self.drag or self.view.hit(event.x, event.y)
        if self.model.hover != action:
            self.model.hover = action
            self.canvas.configure(cursor='hand2' if action else '')
            self.dirty = True
        if self.drag:
            value = self.view.fraction(self.drag, event.x)
            if self.drag == 'volume':
                self.set_volume(value*100)
            elif self.queue.order:
                self.model.progress = value
                self.dirty = True

    def leave(self, event):
        self.model.hover = ''
        self.dirty = True

    def release(self, event):
        if self.drag == 'seek':
            self.seek(self.view.fraction('seek', event.x))
        self.drag = ''

    def tick(self):
        started = time.monotonic()
        self.collect()
        m = self.model
        s = self.transport.snapshot()
        if s is not self.last:
            self.last = s
            m.state = s.state
            m.color_label = s.color_label
            m.display_ratio = s.display_ratio
            if s.image is not None:
                m.image, m.video_index = s.image, s.video_index
            elif s.state in ('loading', 'error', 'idle'):
                m.image, m.video_index = None, -1
            if s.frames and self.drag != 'seek':
                m.progress = s.position / s.frames
            if s.frames and self.queue.order:
                track = self.queue.path
                self.frame = 0 if s.state == 'ended' else s.position * track.rate // s.rate
                if not self.played and (s.pcm or (s.state == 'ended' and not self.paused)
                                        or (track.video and s.state == 'playing' and s.image is not None)):
                    self.session.remember(Mark.at(track, self.frame))
                    self.played = True
                elif self.played and m.history and m.history[0].path == track.path:
                    m.history[0] = Mark.at(track, self.frame)
                self.changed()
            if s.state == 'ended' and self.queue.advance(None):
                self.load(self.paused)
            elif s.state == 'error':
                self.notice(s.error)
            self.update_caption()
            self.dirty = True
        if self.save_after is not None and time.monotonic() >= self.save_after:
            self.save()
        if m.message and time.monotonic() >= self.notice_until:
            m.message = ''
            self.dirty = True
        video = bool(self.queue.order and self.queue.path.video)
        if not video and (s.state == 'playing' or self.spectrum.level.max() > .02):
            m.levels = self.spectrum.update(s.pcm if s.state == 'playing' else b'')
            self.dirty = True
        if m.fullscreen:
            visible = bool(self.drag or m.message or m.state != 'playing' or started < self.controls_until)
            if visible != m.controls_visible:
                m.controls_visible = visible
                m.hover = ''
                self.canvas.configure(cursor='' if visible else 'none')
                self.dirty = True
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        fits = (w >= 480 and h >= 158) if m.mini else (w >= 890 and h >= 610)
        if self.dirty and self.canvas.winfo_ismapped() and fits:
            frame = self.view.render(m, w, h)
            self.photo = ImageTk.PhotoImage(frame, master=self.root)
            self.canvas.itemconfigure(self.image_id, image=self.photo)
            self.dirty = False
        # Sample the transport's latest frame instead of queuing overdue redraws.
        elapsed = int((time.monotonic() - started) * 1000)
        delay = max(1, 16 - elapsed) if video and m.state == 'playing' else 40
        self.timer = self.root.after(delay, self.tick)

    def close(self):
        self.root.after_cancel(self.timer)
        latest = self.transport.snapshot()
        if latest.frames and self.queue.order:
            self.frame = 0 if latest.state == 'ended' else latest.position * self.queue.path.rate // latest.rate
            if self.played and self.session.history and self.session.history[0].path == self.queue.path.path:
                self.session.history[0] = Mark.at(self.queue.path, self.frame)
        self.save()
        if self.disconnect:
            self.disconnect()
            self.disconnect = None
        self.photo = self.badge = None
        self.root.destroy()
        self.jobs.shutdown(wait=False, cancel_futures=True)
        self.transport.close()
