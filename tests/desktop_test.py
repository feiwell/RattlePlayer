"""Windows UI model, off-screen painting and real silent desktop integration."""
import os
from dataclasses import replace
from pathlib import Path
import sys
import tempfile
import time
import tkinter as tk
import unittest
import wave
import numpy as np
from PIL import ImageTk

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop.app import Player, scan
from desktop.art import Spectrum
from desktop.media import Track
from desktop.session import Mark
from desktop.view import Model, View
from scripts.playlist import Playlist
from flac_vectors import silent_flac


def demo():
    entries = [('山间回声', 'Field Recordings', '日落之前', 44100, 24, 242),
               ('静谧海岸', 'Ocean Field', '', 48000, 16, 189),
               ('雨落在窗前', 'Room 05', '', 96000, 24, 315),
               ('流动的风', 'Air & Light', '', 48000, 16, 246)]
    tracks = [Track(Path(f'{name}.wav'), name, artist, album, rate, 2, bits, sec, False)
              for name, artist, album, rate, bits, sec in entries]
    # Synthetic noise to exercise spectrum rendering; no audio output.
    rng = np.random.default_rng(3)
    pcm = np.cumsum(rng.normal(0, 160, (960, 2)), axis=0).astype('<i2').tobytes()
    return Model(Playlist(tracks), state='playing', progress=.341, levels=Spectrum().update(pcm))


class DesktopTest(unittest.TestCase):
    def test_spectrum(self):
        meter = Spectrum()
        self.assertEqual(meter.update(b'').max(), 0)
        signal = (np.sin(2*np.pi*1000*np.arange(960)/48000)*24000).astype('<i2')
        level = meter.update(np.column_stack((signal, -signal)).tobytes())
        peak = level.argmax()
        self.assertGreater(level[peak], .85)
        self.assertLessEqual(meter.edges[peak], 1000*1024/48000)
        self.assertGreater(meter.edges[peak+1], 1000*1024/48000)
        self.assertLess(meter.update(b'').max(), level.max())

    def test_playlist(self):
        q = Playlist(['a', 'b', 'c'])
        q.index = 1
        q.toggle_shuffle()
        q.extend(['d', 'e'])
        q.remove(0)
        self.assertEqual(q.path, 'b')
        q.remove(0)
        self.assertEqual(sorted(q.order), [0, 1, 2])
        q.toggle_shuffle()
        q.mode = 2
        item = q.path
        self.assertTrue(q.advance(None))
        self.assertEqual(q.path, item)
        while q.order:
            q.remove(0)
        self.assertFalse(q.advance(None))

    def test_renderer(self):
        view = View()
        model = demo()
        long_title = replace(model.queue.path, title='长标题 · 夜晚的山间回声 ' * 12, artist='本地录音' * 24)
        model.queue.extend([long_title] * 12)
        model.queue.index = model.scroll = 4
        for w, h in ((890, 610), (1100, 720), (1500, 840)):
            self.assertEqual(view.render(model, w, h).size, (w, h))
            self.assertIn('row:4', view.hits)
            for key, (x, y, right, bottom) in view.hits.items():
                self.assertEqual(view.hit((x+right)//2, (y+bottom)//2), key)
                if key in ('volume', 'seek'):
                    self.assertEqual(view.fraction(key, x-90), 0)
                    self.assertEqual(view.fraction(key, right+90), 1)
        self.assertEqual(len(scan(['invalid.mp3', 'missing.wav'])[1]), 2)

    @unittest.skipUnless(os.name == 'nt', 'Windows Tk + Ubuntu WSLg')
    def test_hidden_window_and_silent_queue(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory)/name for name in ('第一首.wav', '第二首.wav')]
            for path, rate in zip(paths, [44100, 96000]):
                with wave.open(str(path), 'wb') as f:
                    f.setparams((1, 2, rate, rate, 'NONE', 'NONE'))
                    f.writeframes(bytes(rate*2))
            paths.insert(1, Path(directory)/'中间 静音.flac')
            paths[1].write_bytes(silent_flac())
            root = tk.Tk()
            root.withdraw()
            app = Player(root)
            def wait_for(ok):
                limit = time.monotonic() + 10
                while not ok():
                    root.update()
                    if app.model.state == 'error' or time.monotonic() > limit:
                        self.fail((app.model.state, app.model.message, app.model.progress))
                    time.sleep(.01)
            try:
                self.assertIsNotNone(app.disconnect)
                app.add(paths)
                wait_for(lambda: app.model.state == 'paused')
                self.assertEqual(app.model.progress, 0)
                image = ImageTk.PhotoImage(app.view.render(app.model, 1100, 720), master=root)
                self.assertEqual(image.width(), 1100)
                app.set_volume(41)
                app.act('mute')
                app.seek(.75)
                wait_for(lambda: app.transport.snapshot().position == 33075)
                app.act('toggle')
                wait_for(lambda: app.queue.index == 1 and app.model.state == 'playing')
                self.assertEqual(app.queue.path.container, 'FLAC')
                self.assertEqual(app.transport.snapshot().rate, 44100)
                self.assertTrue(app.transport.snapshot().muted)
                self.assertEqual(app.transport.snapshot().volume, 41)
                wait_for(lambda: app.queue.index == 2 and app.model.state == 'playing')
                self.assertEqual(app.queue.path.container, 'WAV')
                wait_for(lambda: app.model.state == 'ended')
                app.act('remove:0')
                self.assertEqual(app.queue.path.path, paths[2])
                app.clear()
                self.assertFalse(app.queue.order)
            finally:
                app.close()


if __name__ == '__main__':
    if '--preview' in sys.argv:
        (ROOT/'build').mkdir(exist_ok=True)
        view = View()
        view.render(demo(), 1100, 720).save(ROOT/'build/desktop-preview.png')
        view.render(demo(), 890, 610).save(ROOT/'build/desktop-compact.png')
        view.render(Model(Playlist([])), 1100, 720).save(ROOT/'build/desktop-empty.png')
        sample = demo()
        sample.show_history = True
        sample.history = [Mark.at(t, t.rate * seconds) for t, seconds in zip(sample.queue.paths, [82, 0, 153, 27])]
        view.render(sample, 1100, 720).save(ROOT/'build/desktop-history.png')
        sample.mini = True
        view.render(sample, 520, 158).save(ROOT/'build/desktop-mini.png')
    else:
        unittest.main()
