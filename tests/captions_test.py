"""Off-screen subtitle layout. No WSL, external media, window or device."""
from dataclasses import replace
from pathlib import Path
import sys
import unittest

from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.art import font
from desktop.media import Track
from desktop.view import Model, ORANGE, View, _caption_lines
from scripts.playlist import Playlist


class CaptionsTest(unittest.TestCase):
    def setUp(self):
        track = Track(Path('暮色航线.mkv'), '暮色航线', 'H.264 + AAC-LC', '', 48000, 1,
                      16, 8, False, container='MKV', video=True, width=480, height=270, fps=24)
        self.view = View()
        self.model = Model(Playlist([track]), state='playing', image=Image.new('RGB', (480, 270), '#7c5361'),
                           caption='远处亮起一点灯火。\nA light appears.', subtitle_loaded=True)

    def bounds(self, w, h):
        without = self.view.render(replace(self.model, caption=''), w, h)
        with_text = self.view.render(self.model, w, h)
        return ImageChops.difference(without, with_text).getbbox()

    def test_measured_wrapping_and_limit(self):
        face = font(19, True)
        width = face.getlength('night sky') + 1
        lines = _caption_lines('night sky over water\n星空下的海面', face, width, 6)
        self.assertEqual(lines[0], 'night sky')
        self.assertEqual(''.join(lines).replace(' ', ''), 'nightskyoverwater星空下的海面')
        self.assertTrue(all(face.getlength(line) <= width for line in lines))
        lines = _caption_lines('abc' * 300, face, width, 3)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[-1].endswith('…'))
        self.assertTrue(all(face.getlength(line) <= width for line in lines))

    def test_compact_window_has_separate_actions(self):
        for loaded, enabled in ((False, True), (True, False), (True, True)):
            model = replace(self.model, subtitle_loaded=loaded, subtitle_enabled=enabled)
            image = self.view.render(model, 890, 610)
            for action in ('subtitles', 'load_subtitles', 'fullscreen', 'mini'):
                l, t, r, b = self.view.hits[action]
                self.assertLess(r, self.view.queue_left)
                self.assertLess(b, 72)
                for x in (l, (l+r)//2, r):
                    self.assertEqual(self.view.hit(x, (t+b)//2), action)
            region = image.crop(self.view.hits['subtitles'])
            colors = {color for _, color in region.getcolors(maxcolors=region.width*region.height)}
            self.assertEqual(Image.new('RGB', (1, 1), ORANGE).getpixel((0, 0)) in colors, loaded and enabled)
        x0, y0, x1, y1 = self.bounds(890, 610)
        self.assertTrue(0 < x0 < x1 < 560)
        self.assertTrue(72 < y0 < y1 < 393)
        self.assertGreater(y1-y0, 25)  # two lines
        self.model.subtitle_enabled = False
        self.assertIsNone(self.bounds(890, 610))

    def test_fullscreen_controls_and_notice_do_not_cover_text(self):
        self.model.fullscreen = True
        self.model.controls_visible = False
        x0, y0, x1, y1 = self.bounds(1280, 720)
        self.assertEqual(set(self.view.hits), {'picture'})
        self.assertTrue(0 < x0 < x1 < 1280 and 592 < y1 < 720)
        self.model.message = '已选择字幕'
        self.assertLess(self.bounds(1280, 720)[3], 720-128-54)
        for key in ('subtitles', 'load_subtitles', 'fullscreen'):
            l, t, r, b = self.view.hits[key]
            self.assertEqual(self.view.hit((l+r)//2, (t+b)//2), key)
        self.model.message = ''
        self.model.controls_visible = True
        self.model.hover = 'subtitles'
        self.assertLess(self.bounds(1280, 720)[3], 720-128-54)

    def test_portrait_letterbox_and_mini(self):
        self.model.image = Image.new('RGB', (90, 160), '#7c5361')
        self.model.caption = '窗外是一片海，海上有一艘船。' * 1000
        x0, y0, x1, y1 = self.bounds(890, 610)
        self.assertTrue(189 <= x0 < x1 <= 370)
        self.assertTrue(72 < y0 < y1 < 393)
        self.model.mini = True
        self.assertIsNone(self.bounds(520, 158))
        self.assertNotIn('subtitles', self.view.hits)
        self.assertNotIn('load_subtitles', self.view.hits)

    def test_source_image_unmodified_on_caption_change(self):
        self.model.fullscreen = True
        self.model.controls_visible = False
        original = self.model.image.copy()
        first = self.view.render(self.model, *original.size)
        second = self.view.render(replace(self.model, caption='下一句'), *original.size)
        self.assertIsNotNone(ImageChops.difference(first, second).getbbox())
        self.assertIsNone(ImageChops.difference(original, self.model.image).getbbox())
        bare = self.view.render(replace(self.model, caption=''), *original.size)
        self.assertIsNone(ImageChops.difference(original, bare).getbbox())


if __name__ == '__main__':
    unittest.main()
