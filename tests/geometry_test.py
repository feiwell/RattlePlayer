"""Real WSL transport and off-screen geometry checks. No audio output."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop.media import Track
from desktop.transport import Transport
from desktop.view import Model, View, format_label, picture_size
from scripts.playlist import Playlist
from mkv_aspect_vectors import geometry
from mkv_color_vectors import _mkv, _video
from mp4_aspect_vectors import with_pasp

FIXTURES = ROOT/'tests/fixtures'


class DisplayTest(unittest.TestCase):
    def test_viewport_bounds(self):
        for w, h in ((1, 1), (98, 98), (640, 360), (381, 1920), (4096, 2160)):
            for ratio in ((4, 3), (16, 9), (2**44-1, 1), (1, 2**43-1), (4095, 2159)):
                x, y = picture_size(w, h, ratio)
                self.assertTrue(1 <= x <= w and 1 <= y <= h)
                self.assertTrue(x == w or y == h)
                if x > 1 and y > 1:
                    self.assertLessEqual(2*abs(x*ratio[1]-y*ratio[0]), max(ratio))

    @unittest.skipUnless(os.name == 'nt', 'Windows fonts')
    def test_view_fits_visible_region_in_each_mode(self):
        track = Track(Path('four.mp4'), 'Four', 'H.264', '', 48000, 0, 16, 1, False,
                      container='MP4', video=True, width=720, height=576, fps=25)
        view = View()
        model = Model(Playlist([track]), state='playing', controls_visible=False,
                      image=Image.new('RGB', (720, 576), 'white'), display_ratio=(720*16, 576*15))
        self.assertIn('4:3', format_label(track, display_ratio=model.display_ratio))
        for mode, size, region in (('fullscreen', (1280, 720), (0, 0, 1280, 720)),
                                   ('normal', (990, 630), (0, 72, 660, 413)),
                                   ('mini', (520, 158), (17, 15, 115, 113))):
            model.fullscreen = mode == 'fullscreen'
            model.mini = mode == 'mini'
            area = view.render(model, *size).crop(region)
            w, h = area.size
            tw, th = round(h*4/3), h
            if tw > w:
                tw, th = w, round(w*3/4)
            x, y = (w-tw)//2, (h-th)//2
            self.assertEqual(area.getbbox(), (x, y, x+tw, y+th), mode)

    @unittest.skipUnless(os.name == 'nt', 'Windows desktop + WSL')
    def test_mkv_odd_crop_audio_reload_and_pasp_override(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        player = Transport()
        self.addCleanup(player.close)
        def load(path, audio_number=0):
            player.load(path, 0, True, True, audio_number=audio_number)
            deadline = time.monotonic()+15
            while time.monotonic() < deadline:
                state = player.snapshot()
                if state.state == 'error':
                    self.fail(state.error)
                if state.state == 'paused' and state.video_index == 0:
                    return state
                time.sleep(.005)
            self.fail('timed out before first picture')

        for source, size in (('Twilight-Slices.mp4', 7600), ('hevc10/Twilight-10.mp4', 5015)):
            base = load(FIXTURES/source)
            clip = _video(source, size, 480, 270)
            cropped = Path(folder.name)/'奇数裁切.mkv'
            cropped.write_bytes(_mkv(clip, geometry((5, 7, 6, 10), 3, 4, 3), isolated=True))
            for number in (2, 3):
                shown = load(cropped, number)
                self.assertEqual(shown.display_ratio, (4, 3))
                self.assertEqual(shown.image.size, (469, 253))
                self.assertEqual(shown.image.tobytes(), base.image.crop((5, 7, 474, 260)).tobytes())
        original = FIXTURES/'avc-color/AVC-Untagged.mp4'
        wide = Path(folder.name)/'wide.mp4'
        wide.write_bytes(with_pasp(original.read_bytes(), 4, 3))
        shown, restored = load(wide), load(original)
        self.assertEqual(shown.display_ratio, (384*4, 216*3))
        self.assertEqual(restored.display_ratio, (384, 216))
        self.assertEqual(shown.image.tobytes(), restored.image.tobytes())


if __name__ == '__main__':
    unittest.main()
