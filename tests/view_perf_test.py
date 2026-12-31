"""Off-screen parity and snapshot ownership for fullscreen video."""
from dataclasses import replace
import os
from pathlib import Path
import sys
import unittest

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.media import Track
from desktop.view import Model, View
from scripts.playlist import Playlist


class FullscreenTest(unittest.TestCase):
    def setUp(self):
        track = Track(Path('frame.mkv'), 'Frame', 'HEVC', '', 48000, 2, 16, 90,
                      False, container='MKV', video=True, width=720, height=576, fps=25)
        self.frame = Image.frombytes('RGB', (720, 576), bytes(range(256)) * (720 * 576 * 3 // 256))
        self.frame.info['transparency'] = (0, 1, 2)
        self.model = Model(Playlist([track]), state='playing', image=self.frame,
                           fullscreen=True, controls_visible=False)

    def test_private_snapshots(self):
        view = View()
        original = self.frame.tobytes()
        for size in (self.frame.size, (640, 360), (960, 540)):
            with self.subTest(size=size):
                model = replace(self.model, display_ratio=size)
                expected = self.frame.resize(size, Image.Resampling.BILINEAR).tobytes()
                first = view.render(model, *size)
                second = view.render(model, *size)
                self.assertEqual(first.tobytes(), expected)
                self.assertEqual(first.info, {})
                first.paste('red', (0, 0, *size))
                self.assertEqual(second.tobytes(), expected)
                self.assertEqual(self.frame.tobytes(), original)
                self.assertIn('transparency', self.frame.info)
                self.assertEqual(view.hits, {'picture': (0, 0, size[0]-1, size[1]-1)})

    @unittest.skipUnless(os.name == 'nt', 'Windows fonts')
    def test_overlays_match_paste_path(self):
        size = (960, 540)
        model = replace(self.model, display_ratio=(16, 9), subtitle_loaded=True,
                        caption='字幕\nCaption', track_menu=True, hover='tracks')
        # Opaque RGBA at target size uses the regular canvas and paste path.
        ref = self.frame.resize(size, Image.Resampling.BILINEAR)
        ref.info.clear()
        reference = ref.convert('RGBA')
        view, baseline = View(), View()
        for visible, progress in ((True, .2), (False, .5), (True, .8)):
            model = replace(model, controls_visible=visible, progress=progress)
            actual = view.render(model, *size)
            expected = baseline.render(replace(model, image=reference), *size)
            self.assertEqual(actual.tobytes(), expected.tobytes())
            self.assertEqual(view.hits, baseline.hits)


if __name__ == '__main__':
    unittest.main()
