"""Windows desktop integration: real Rattle MKV, paused seeks and caption swaps."""
from pathlib import Path
import os
import shutil
import sys
import tempfile
import time
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop.app import Player
from desktop.session import Session

FIXTURES = ROOT / 'tests' / 'fixtures'


@unittest.skipUnless(os.name == 'nt', 'Windows desktop + WSL')
class MatroskaDesktop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.movie = self.folder/'暮色 & 航线.MKV'
        shutil.copyfile(FIXTURES/'Twilight.mkv', self.movie)
        self.english = FIXTURES/'Twilight-English.ass'
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = Player(self.root, session_path=self.folder/'session.json')
        self.addCleanup(self.app.close)
        self.app.act('mute')

    def wait(self, check):
        deadline = time.monotonic()+12
        while True:
            self.root.update()
            m = self.app.model
            if time.monotonic() > deadline or m.state == 'error':
                self.fail((m.state, m.video_index, self.app.frame, m.caption, m.message))
            if check(m):
                return
            time.sleep(.005)

    def test_auto_seek_toggle_manual_and_switch(self):
        shutil.copyfile(FIXTURES/'Twilight-MKV.srt', self.movie.with_suffix('.srt'))
        a = self.app
        a.add([self.movie, FIXTURES/'baseline.mp4'])
        self.wait(lambda m: m.state == 'paused' and m.caption == '日落前，我们离开了码头。')
        self.assertEqual((a.queue.path.container, a.queue.path.seconds, a.queue.path.fps), ('MKV', 8, 24))
        a.seek(.5)
        self.wait(lambda m: m.video_index == 96 and m.caption == '看，船灯亮了。')
        self.assertEqual(a.frame, 192000)
        a.save()
        _, position, skipped = Session.read(a.session_path).restore()
        self.assertEqual((position, skipped), (192000, 0))
        a.key(SimpleNamespace(keysym='v', state=0))
        self.assertFalse(a.model.caption)
        a.act('subtitles')
        self.assertEqual(a.model.caption, '看，船灯亮了。')
        # A mock call history would keep the Tk parent alive until
        # cyclic GC, which can run on a worker after root.destroy().
        with patch('desktop.app.filedialog.askopenfilename', new=lambda **kw: str(self.english)):
            a.key(SimpleNamespace(keysym='t', state=4))
        self.wait(lambda m: m.caption == 'Look, the lantern is lit.')
        a.seek(1.875/8)
        self.wait(lambda m: a.frame == 90000 and not m.caption)
        a.seek(.75)
        self.wait(lambda m: m.caption == "Follow that light\nand we'll find our way home.")
        a.act('next')
        self.wait(lambda m: m.state == 'paused' and m.video_index == 0)
        self.assertFalse(a.model.caption or a.model.subtitle_loaded)
        a.act('prev')
        self.wait(lambda m: m.state == 'paused' and m.caption.startswith('We left'))
        a.seek(.97)
        self.wait(lambda m: m.video_index >= 185)
        a.act('toggle')
        self.wait(lambda m: a.queue.index == 1 and m.state == 'playing')
        self.assertFalse(a.model.caption or a.model.subtitle_loaded)

    def test_hevc_tracks_and_mp4_decode_same_picture(self):
        a = self.app
        a.add([FIXTURES/'Twilight-HEVC-Tracks.mkv', FIXTURES/'hevc'/'Twilight-HEVC.mp4'])
        self.wait(lambda m: m.state == 'paused' and m.video_index == 0 and a.subtitle_number == 5)
        self.assertEqual(a.queue.path.artist, 'H.265 + AAC-LC')
        a.seek(.5)
        self.wait(lambda m: m.video_index == 96 and m.caption == '看，船灯亮了。')
        expected = a.last.image.tobytes()
        a.act('audio_track')
        a.act('subtitle_track')
        self.wait(lambda m: m.state == 'paused' and m.video_index == 96 and m.caption == 'Look, the lantern is lit.')
        self.assertEqual((a.audio_number, a.model.audio_codec, a.frame), (3, 'AC-3', 192000))
        a.seek(.9375)
        self.wait(lambda m: m.video_index == 180)
        a.act('toggle')
        self.wait(lambda m: a.queue.index == 1 and m.state == 'playing' and m.video_index >= 1)
        self.assertTrue(a.last.muted and not any(a.last.pcm))
        self.assertEqual((a.queue.path.container, a.model.caption, a.model.track_menu), ('MP4', '', False))
        a.act('toggle')
        self.wait(lambda m: m.state == 'paused')
        for index in (168, 24, 96):
            a.seek(index/192)
            self.wait(lambda m: m.video_index == index)
        self.assertEqual(expected, a.last.image.tobytes())

    def test_hevc_b_pyramid_paused_switch_and_resume(self):
        self.verify_reordered_movie('Twilight-B-Tracks.mkv', 'hevc-b/Twilight-B.mp4', 'H.265')

    def test_hevc_main10_cross_container_and_tracks(self):
        self.verify_reordered_movie('Twilight-10-Tracks.mkv', 'hevc10/Twilight-10.mp4', 'H.265 Main 10')

    def test_hevc_slices_cross_container_and_tracks(self):
        self.verify_reordered_movie('hevc-slices/Twilight-Slices10.mkv',
                                    'hevc-slices/Twilight-Slices10.mp4', 'H.265 Main 10')

    def verify_reordered_movie(self, movie, mp4, codec):
        # 4.125 s is an exact PTS and phase boundary in both test containers.
        a = self.app
        a.add([FIXTURES/movie, FIXTURES/mp4])
        self.wait(lambda m: m.state == 'paused' and m.video_index == 0 and a.subtitle_number == 5)
        self.assertEqual(a.queue.path.artist, codec+' + AAC-LC')
        a.seek(99/192)
        self.wait(lambda m: m.video_index == 99 and m.caption == '看，船灯亮了。')
        expected = a.last.image.tobytes()
        self.assertEqual(a.last.position, 198000)
        a.act('subtitle_track')
        a.act('audio_track')
        self.wait(lambda m: m.state == 'paused' and m.video_index == 99 and m.caption == 'Look, the lantern is lit.')
        self.assertEqual((a.audio_number, a.model.audio_codec), (3, 'AC-3'))
        self.assertEqual(expected, a.last.image.tobytes())
        a.save()
        _, frame, skipped = Session.read(a.session_path).restore()
        self.assertEqual((frame, skipped), (198000, 0))
        a.act('toggle')
        self.wait(lambda m: m.state == 'playing' and m.video_index >= 104)
        self.assertTrue(a.last.muted and not any(a.last.pcm))
        a.act('toggle')
        self.wait(lambda m: m.state == 'paused')
        for index in (171, 3, 123, 99):
            a.seek(index/192)
            self.wait(lambda m: m.video_index == index and m.state == 'paused')
        self.assertEqual(expected, a.last.image.tobytes())
        a.act('next')
        self.wait(lambda m: a.queue.index == 1 and m.video_index == 0 and m.state == 'paused')
        self.assertEqual(a.queue.path.artist, codec+' + AAC-LC')
        a.seek(99/192)
        self.wait(lambda m: m.video_index == 99)
        self.assertEqual(expected, a.last.image.tobytes())
        self.assertFalse(a.timeline or a.model.caption or a.model.track_menu)
        a.seek(183/192)
        self.wait(lambda m: m.video_index == 183)
        a.act('toggle')
        self.wait(lambda m: m.state == 'ended')
        self.assertEqual((a.last.video_index, a.last.position), (191, 384000))

    def test_sidecar_drop_invalid_replacement_and_clear(self):
        a = self.app
        a.add([self.english, self.movie])
        self.wait(lambda m: m.state == 'paused' and m.caption.startswith('We left'))
        self.assertEqual(len(a.queue.order), 1)
        broken = self.folder/'bad.srt'
        broken.write_text('no time codes', encoding='utf8')
        a.add([broken])
        self.wait(lambda m: '字幕' in m.message)
        self.assertTrue(a.model.caption.startswith('We left'))
        a.add([FIXTURES/'Twilight-MKV.srt'])
        a.clear()
        a.jobs.submit(lambda: None).result(timeout=5)
        a.collect()
        self.assertFalse(a.model.subtitle_loaded or a.model.caption or a.subtitle_paths or a.timeline)

    def test_tracks_menu_audio_timebase_and_subtitle_cycle(self):
        a = self.app
        a.add([FIXTURES/'Twilight-Tracks.mkv'])
        self.wait(lambda m: m.state == 'paused' and m.caption.startswith('日落前'))
        self.assertEqual((a.audio_number, a.subtitle_number), (2, 5))
        self.assertTrue(a.model.track_menu)
        a.seek(.5)
        self.wait(lambda m: m.caption == '看，船灯亮了。' and m.video_index == 96)
        before = a.last.image.tobytes()
        a.key(SimpleNamespace(keysym='t', state=0))
        self.wait(lambda m: m.caption == 'Look, the lantern is lit.')
        self.assertEqual(a.subtitle_number, 6)
        # Exercise real Tcl menu commands but not a visible blocking popup.
        menus = []
        with patch.object(tk.Menu, 'tk_popup', new=lambda menu, *args: menus.append(menu)):
            a.act('tracks')
        menu, = menus
        try:
            self.assertIn('AC-3', menu.entrycget(2, 'label'))
            menu.invoke(2)
        finally:
            menu.destroy()
        self.wait(lambda m: m.state == 'paused' and m.audio_codec == 'AC-3' and m.video_index == 96)
        self.assertEqual((a.last.rate, a.last.position, a.last.muted), (48000, 192000, True))
        self.assertEqual(before, a.last.image.tobytes())
        a.set_volume(23)
        a.key(SimpleNamespace(keysym='a', state=0))
        self.wait(lambda m: m.state == 'paused' and a.last.rate == 44100)
        self.assertEqual((a.audio_number, a.last.position, a.frame, a.last.volume), (4, 176400, 192000, 23))
        self.assertEqual(a.model.caption, 'Look, the lantern is lit.')
        self.assertEqual(before, a.last.image.tobytes())
        a.save()
        _, frame, skipped = Session.read(a.session_path).restore()
        self.assertEqual((frame, skipped), (192000, 0))
        a.act('toggle')
        self.wait(lambda m: m.state == 'playing' and m.video_index >= 99)
        start = a.last.position / a.last.rate
        a.act('audio_track')
        self.wait(lambda m: m.state == 'playing' and a.last.rate == 48000 and a.last.pcm)
        self.assertEqual((a.audio_number, a.last.muted, a.last.volume), (2, True, 23))
        self.assertLess(abs(a.last.position/a.last.rate-start), .4)
        self.assertFalse(any(a.last.pcm))
        a.act('audio_track')
        self.wait(lambda m: m.state == 'playing' and m.audio_codec == 'AC-3' and a.last.pcm)
        self.assertEqual(a.subtitle_number, 6)
        self.assertTrue(a.last.muted and not any(a.last.pcm))
        a.seek(.94)
        self.wait(lambda m: m.state == 'ended')
        self.assertEqual((a.last.video_index, a.last.position, a.model.caption), (191, 384000, ''))

    def test_external_priority_then_embedded_and_stale_result(self):
        shutil.copyfile(FIXTURES/'Twilight-Tracks.mkv', self.movie)
        shutil.copyfile(self.english, self.movie.with_suffix('.ass'))
        a = self.app
        a.add([self.movie, FIXTURES/'baseline.mp4'])
        self.wait(lambda m: m.state == 'paused' and m.track_menu and m.caption.startswith('We left'))
        self.assertEqual(a.subtitle_number, 0)
        a.act('subtitle_track')
        self.wait(lambda m: m.caption.startswith('日落前'))
        a.act('subtitles')
        self.assertFalse(a.model.caption)
        a.select_subtitle(6)
        self.wait(lambda m: m.subtitle_enabled and a.subtitle_number == 6)
        a.act('subtitle_track')
        self.assertEqual(a.subtitle_number, 0)
        self.assertEqual(a.timeline.path, self.movie.with_suffix('.ass'))
        a.select_subtitle(5)
        a.act('next')
        self.wait(lambda m: m.state == 'paused' and a.queue.index == 1)
        self.assertFalse(a.catalog or a.model.track_menu or a.model.caption or a.timeline)


if __name__ == '__main__':
    unittest.main()
