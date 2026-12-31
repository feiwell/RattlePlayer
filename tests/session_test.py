"""Isolated local playback memory, including a restart with the real WSL core."""
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.app import Player
from desktop.media import inspect_track
from desktop.session import Mark, Session, MAX_HISTORY
from desktop.view import Model, View
from scripts.playlist import Playlist
from flac_vectors import silent_flac


class SessionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.file = self.root / 'local' / 'session.json'
        self.tracks = [self.track('静音 甲', 44100), self.track('静音 乙', 48000)]

    def track(self, name, rate):
        path = self.root / (name + '.wav')
        with wave.open(str(path), 'wb') as f:
            f.setparams((1, 2, rate, rate*3, 'NONE', 'NONE'))
            f.writeframes(bytes(rate*6))
        return inspect_track(path)

    def test_duplicate_rows_and_missing_files(self):
        a, b = self.tracks
        q = Playlist([a, b, a])
        q.order, q.index, q.mode, q.shuffle = [1, 2, 0], 1, 2, True
        session = Session(0, True)
        session.capture(q, 22050)
        session.save(self.file)
        restored = Session.read(self.file)
        self.assertEqual((restored.volume, restored.muted, restored.mode, restored.shuffle), (0, True, 2, True))
        queue, frame, skipped = restored.restore()
        self.assertEqual((queue.order, queue.index, frame, skipped), ([1, 2, 0], 1, 22050, 0))
        b.path.rename(self.root/'moved.wav')
        queue, frame, skipped = restored.restore()
        self.assertEqual((queue.order, queue.index, frame, skipped), ([1, 0], 0, 22050, 1))
        self.track('静音 甲', 96000)
        self.assertEqual(restored.restore()[1], 0)

    def test_missing_current_and_invalid_state(self):
        s = Session()
        s.capture(Playlist(self.tracks), 10000)
        self.tracks[0].path.rename(self.root/'gone.wav')
        q, frame, skipped = s.restore()
        self.assertEqual((q.path, frame, skipped), (self.tracks[1], 0, 1))
        self.file.parent.mkdir()
        for raw in [b'{', b'[]', b'null', b'\xff', b'{"version":2}']:
            self.file.write_bytes(raw)
            self.assertEqual(Session.read(self.file), Session())
        for path in ('../relative.wav', r'\\remote\share\track.wav', 'C:/a.exe', 'C:/bad\0.wav'):
            self.file.write_text(json.dumps(dict(version=1, paths=[path], order=[0],
                                                muted='yes', volume=True, history=[None, {}])))
            self.assertEqual(Session.read(self.file), Session())

    def test_atomic_save_and_bounded_history(self):
        s = Session()
        for i in range(62):
            t = replace(self.tracks[0], path=self.root/f'{i}.wav')
            s.remember(Mark.at(t, i))
        s.remember(Mark.at(t, 17))
        s.save(self.file)
        first = Session.read(self.file)
        self.assertEqual(len(first.history), MAX_HISTORY)
        self.assertEqual([x.frame for x in first.history[:2]], [17, 60])
        s.volume = 35
        with patch('desktop.session.os.replace', side_effect=OSError('busy')):
            with self.assertRaises(OSError):
                s.save(self.file)
        self.assertEqual(Session.read(self.file), first)
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])

    def test_mini_and_recent_layout(self):
        view, model = View(), Model(Playlist(self.tracks), mini=True)
        for width in (480, 520):
            self.assertEqual(view.render(model, width, 158).size, (width, 158))
            for name in ('toggle', 'prev', 'next', 'seek', 'volume', 'mute', 'mini', 'open'):
                l, t, r, b = view.hits[name]
                self.assertEqual(view.hit((l+r)//2, (t+b)//2), name)
        model.mini = False
        model.show_history = True
        model.history = [Mark.at(t, 1000) for t in self.tracks]
        model.hover = 'recent:1'
        view.render(model, 890, 610)
        self.assertIn('forget:1', view.hits)
        self.assertIn('clear_history', view.hits)
        self.assertNotIn('clear', view.hits)

    @unittest.skipUnless(os.name == 'nt', 'Windows Tk + WSLg')
    def test_drop_target_after_mode_change(self):
        import ctypes as ct
        from ctypes import wintypes as wt
        style = ct.WinDLL('user32').GetWindowLongW
        style.argtypes = (wt.HWND, ct.c_int)
        root = tk.Tk()
        root.withdraw()
        app = Player(root)
        try:
            for mini in (False, True, False):
                if app.model.mini != mini:
                    app.mini()
                root.update_idletasks()
                hwnd = int(str(root.tk.call('wm', 'frame', '.')), 0)
                self.assertTrue(style(hwnd, -20) & 0x10, 'WS_EX_ACCEPTFILES was lost')
        finally:
            app.close()

    @unittest.skipUnless(os.name == 'nt', 'Windows Tk + WSLg')
    def test_paused_flac_resume(self):
        path = self.root / '静音 断点.flac'
        path.write_bytes(silent_flac(44100, 132300))
        saved = Session(volume=23, muted=True)
        saved.capture(Playlist([inspect_track(path)]), 66150)
        saved.save(self.file)
        root = tk.Tk()
        root.withdraw()
        app = Player(root, session_path=self.file)
        try:
            deadline = time.monotonic()+10
            while app.model.state != 'paused':
                root.update()
                if app.model.state == 'error' or time.monotonic() > deadline:
                    self.fail((app.model.state, app.model.message))
                time.sleep(.01)
            state = app.transport.snapshot()
            self.assertEqual((state.position, state.frames, state.pcm), (66150, 132300, b''))
            self.assertEqual(app.queue.path.container, 'FLAC')
        finally:
            app.close()

    @unittest.skipUnless(os.name == 'nt', 'Windows Tk + WSLg')
    def test_restart_and_history_playback(self):
        def wait_for(check):
            limit = time.monotonic()+10
            while not check():
                root.update()
                if time.monotonic() > limit or app.model.state == 'error':
                    self.fail((app.model.state, app.model.message, app.frame))
                time.sleep(.01)

        root = tk.Tk()
        root.withdraw()
        app = Player(root, session_path=self.file)
        try:
            app.add([t.path for t in self.tracks])
            wait_for(lambda: app.model.state == 'paused')
            self.assertFalse(app.model.history)
            app.set_volume(31)
            app.act('mute')
            app.act('toggle')
            wait_for(lambda: bool(app.session.history))
            app.act('toggle')
            wait_for(lambda: app.model.state == 'paused')
            app.seek(.5)
            wait_for(lambda: app.frame == 66150)
            app.act('repeat')
            app.act('shuffle')
            app.act('mini')
            self.assertTrue(app.model.mini)
            app.act('mini')
            self.assertFalse(app.model.mini)
            app.save_after = time.monotonic()
            wait_for(self.file.exists)
            self.assertEqual(Session.read(self.file).current.frame, 66150)
        finally:
            app.close()

        root = tk.Tk()
        root.withdraw()
        app = Player(root, session_path=self.file)
        try:
            wait_for(lambda: app.model.state == 'paused')
            self.assertEqual((app.frame, app.queue.mode, app.queue.shuffle), (66150, 1, True))
            status = app.transport.snapshot()
            self.assertEqual((status.volume, status.muted, status.pcm), (31, True, b''))
            app.clear()
            self.assertEqual(len(app.model.history), 1)
            app.act('history')
            app.act('recent:0')
            wait_for(lambda: app.model.state == 'playing' and app.frame >= 66150)
            self.assertEqual(len(app.queue.order), 1)
            app.act('clear_history')
            self.assertFalse(Session.read(self.file).history)
            self.assertTrue(app.queue.order)
        finally:
            app.close()
        self.assertFalse(Session.read(self.file).history)
        self.assertTrue(all(t.path.exists() for t in self.tracks))


if __name__ == '__main__':
    unittest.main()
