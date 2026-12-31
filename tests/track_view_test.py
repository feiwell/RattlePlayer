"""Track selector layout and hit testing, without a window or decoder."""
from dataclasses import replace
from pathlib import Path
import sys
import unittest

from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.media import Track
from desktop.view import View, Model
from scripts.playlist import Playlist


class TrackViewTest(unittest.TestCase):
    def setUp(self):
        movie = Track(Path('暮色航线.mkv'), '暮色航线', 'H.264 + AAC-LC', '', 48000, 2,
                      16, 8, False, container='MKV', video=True, width=480, height=270, fps=24)
        self.model = Model(Playlist([movie]), state='playing', image=Image.new('RGB', (480, 270), '#583158'),
                           caption='看，船灯亮了。', subtitle_loaded=True, track_menu=True,
                           audio_label='国语 AAC', subtitle_label='简体中文')
        self.view = View()

    def test_controls_and_metadata_stay_separate(self):
        for fullscreen, w, h in ((False, 890, 610), (False, 1100, 720), (True, 1280, 720)):
            with self.subTest(fullscreen=fullscreen, width=w):
                m = replace(self.model, fullscreen=fullscreen)
                image = self.view.render(m, w, h)
                box = self.view.hits['tracks']
                l, t, r, b = box
                self.assertTrue(0 < l < r < self.view.queue_left and 0 < t < b < h-128)
                for key in ('tracks', 'subtitles', 'load_subtitles', 'fullscreen', 'toggle', 'seek'):
                    x0, y0, x1, y1 = self.view.hits[key]
                    for x in (x0, x1, (x0+x1)//2):
                        self.assertEqual(self.view.hit(x, (y0+y1)//2), key)
                if fullscreen:
                    self.assertLess(r, self.view.hits['subtitles'][0])
                else:
                    self.assertGreater(t, self.view.hits['picture'][3])
                changed = self.view.render(replace(m, audio_label='音轨\n'+'a'*600, subtitle_label='日语'*200), w, h)
                diff = ImageChops.difference(image, changed).getbbox()
                self.assertIsNotNone(diff)
                self.assertTrue(l <= diff[0] < diff[2] <= r and t <= diff[1] < diff[3] <= b)
                overlay = self.view.render(replace(m, message='已切换音轨'), w, h)
                self.assertIsNone(ImageChops.difference(image.crop(box), overlay.crop(box)).getbbox())

    def test_hover_and_subtitle_status(self):
        bare = self.view.render(self.model, 890, 610)
        box = self.view.hits['tracks']
        for fields in (dict(hover='tracks'), dict(subtitle_enabled=False), dict(audio_label='英语 AC-3')):
            updated = self.view.render(replace(self.model, **fields), 890, 610)
            self.assertIsNotNone(ImageChops.difference(bare.crop(box), updated.crop(box)).getbbox())
        # Keyboard hints belong in the notice area, not over the button itself.
        hover = self.view.render(replace(self.model, hover='tracks'), 890, 610)
        hint = (0, 610-128-54, box[0], 610-128-8)
        self.assertIsNotNone(ImageChops.difference(bare.crop(hint), hover.crop(hint)).getbbox())
        title = (0, 610-128-86, box[0], 610-128-42)
        self.assertIsNone(ImageChops.difference(bare.crop(title), hover.crop(title)).getbbox())

    def test_hidden_controls_and_mini(self):
        self.view.render(self.model, 1100, 720)
        self.assertIn('tracks', self.view.hits)
        self.view.render(replace(self.model, track_menu=False), 1100, 720)
        self.assertNotIn('tracks', self.view.hits)
        self.view.render(replace(self.model, fullscreen=True, controls_visible=False), 1280, 720)
        self.assertEqual(set(self.view.hits), {'picture'})
        self.view.render(replace(self.model, mini=True), 520, 158)
        self.assertNotIn('tracks', self.view.hits)


if __name__ == '__main__':
    unittest.main()
