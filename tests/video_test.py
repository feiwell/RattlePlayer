"""Video integration with real WSL demux, deterministic images and silent audio."""
from io import BytesIO
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
import wave
from unittest.mock import Mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from desktop.app import Player, scan
from desktop.media import inspect_track
from desktop.session import Session
from desktop.transport import Snapshot, Transport
from desktop.video import AvcReader, Info, Presentation, HEADER, ENTRY, yuv420_image
from desktop.view import Model, View
from scripts.playlist import Playlist
from video_vectors import avi, mov


def still(i, codec='PNG'):
    buf = BytesIO()
    Image.new('RGB', (80, 48), (i*10, 100, 220-i*10)).save(buf, codec, quality=96)
    return buf.getvalue()


class VideoTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def test_i420_ranges(self):
        raw = bytes((16, 235, 16, 235, 128, 128))
        img = yuv420_image(raw, 2, 2)
        self.assertEqual(img.getpixel((0, 0)), (0, 0, 0))
        self.assertEqual(img.getpixel((1, 1)), (255, 255, 255))
        with self.assertRaises(ValueError):
            yuv420_image(raw[:-1], 2, 2)

    def test_prefetch_seek_drains_inflight_reply(self):
        # Hold frame 1 mid-read while a paused seek cancels frames 2..4.
        started = threading.Event()
        release = threading.Event()
        calls = []

        class Pipe:
            def write(self, command):
                calls.append(struct.unpack('<I', command)[0])

            def flush(self):
                pass

            def read(self, size):
                index = calls[-1]
                if index == 0xfffffffc:
                    return (struct.pack('<II', index, 36) if size == 8
                            else struct.pack('<4BQQ4I', 0, 2, 2, 2, 1, 1, 0, 0, 0, 0))
                if size == 8:
                    return struct.pack('<II', index, 6)
                if index == 1:
                    started.set()
                    if not release.wait(5):
                        raise TimeoutError('blocked frame read')
                return bytes([16 + 20*index]*4 + [128, 128])

        pipe = Pipe()
        reader = AvcReader(Mock(stdin=pipe, stdout=pipe), Info(2, 2, 5, 48000, 0, 10, 1, 1))
        self.addCleanup(reader.close)
        self.addCleanup(release.set)
        self.assertEqual(reader.picture(0, True).getpixel((0, 0)), (0, 0, 0))
        self.assertTrue(started.wait(3))
        self.assertEqual(list(reader.pending), [1, 2, 3, 4])
        reader.pending[4].add_done_callback(lambda _: release.set())
        image = reader.picture(9, False)
        self.assertEqual(calls, [0xfffffffc, 0, 1, 9])
        self.assertFalse(reader.pending)
        self.assertEqual(image.getpixel((0, 0)), (210, 210, 210))

    def test_legacy_core_reopens_without_look_ahead(self):
        info = Info(3840, 2160, 7, 48000, 0, 10, 1, 1)
        unsupported = Mock(stdin=BytesIO(), stdout=BytesIO())
        answer = struct.pack('<II4BQQ4I', 0xfffffffc, 36, 0, 2, 2, 2, 16, 9, 0, 0, 0, 0)
        legacy = Mock(stdin=BytesIO(), stdout=BytesIO(answer))
        start = Mock(side_effect=[unsupported, legacy])
        reader = AvcReader.connect(start, info)
        self.addCleanup(reader.close)
        self.assertFalse(reader.look_ahead)
        self.assertEqual(reader.display_ratio, (16, 9))
        self.assertEqual(unsupported.stdin.getvalue(), struct.pack('<I', 0xfffffffa))
        reader._request(7, True)
        with self.assertRaisesRegex(ValueError, '第 8 帧'):
            reader.pending[7].result(timeout=2)
        self.assertEqual(legacy.stdin.getvalue(), struct.pack('<II', 0xfffffffc, 7))
        self.assertEqual(start.call_count, 2)

    def test_large_initial_frame_hints_only_once_while_paused(self):
        info = Info(3840, 2160, 7, 48000, 0, 10, 1, 1)
        answer = struct.pack('<II4BQQ4I', 0xfffffffa, 36, 0, 2, 2, 2, 16, 9, 0, 0, 0, 0)
        source = Mock(stdin=BytesIO(), stdout=BytesIO(answer))
        reader = AvcReader.connect(lambda: source, info)
        self.addCleanup(reader.close)
        for i in (0, 0, 3):
            # Stop the read at the reply header so this test needs no UHD buffer.
            with self.assertRaises(ValueError):
                reader.picture(i, False)
            self.assertFalse(reader.pending)
        rgb = 1 << 29
        self.assertEqual(source.stdin.getvalue(),
                         struct.pack('<4I', 0xfffffffa, rgb | (1 << 30), rgb, rgb | 3))

    def test_prefetch_size_and_incomplete_frame(self):
        info = Info(4096, 2160, 5, 48000, 0, 10, 1, 1)
        source = BytesIO(struct.pack('<II4BQQ4III', 0xfffffffb, 36, 0, 2, 2, 2,
                                      info.width, info.height, 0, 0, 0, 0, 1 << 30, info.picture_bytes))
        reader = AvcReader.connect(lambda: Mock(stdin=BytesIO(), stdout=source), info)
        self.assertTrue(reader.look_ahead)
        self.addCleanup(reader.close)
        self.assertEqual(reader.ahead, 1)
        with self.assertRaisesRegex(ValueError, '数据不完整'):
            reader.picture(0, True)

    @unittest.skipUnless(os.name == 'nt', 'Windows desktop + WSL')
    def test_avc_reference_chain_and_audio_clock(self):
        path = self.folder/'联合 画面 & 声音.mp4'
        path.write_bytes((ROOT/'tests/fixtures/baseline.mp4').read_bytes())
        track = inspect_track(path)
        self.assertEqual((track.width, track.height, track.fps, track.channels, track.artist),
                         (320, 180, 25, 2, 'H.264 + AAC-LC'))
        p = self.player = Transport()
        self.addCleanup(p.close)
        p.load(path, 0, True, True, start_frame=48000)
        first = self.wait(lambda s: s.state == 'paused' and s.video_index == 25)
        self.assertEqual(first.image.size, (320, 180))
        p.seek(.04)
        second = self.wait(lambda s: s.state == 'paused' and s.video_index == 2)
        self.assertNotEqual(first.image.tobytes(), second.image.tobytes())
        p.seek(.5)
        again = self.wait(lambda s: s.state == 'paused' and s.video_index == 25)
        self.assertEqual(first.image.tobytes(), again.image.tobytes())
        p.pause(False)
        moving = self.wait(lambda s: s.state == 'playing' and s.video_index >= 28)
        self.assertTrue(moving.muted and not any(moving.pcm))
        self.assertEqual(moving.position // 1920, moving.video_index)
        p.pause(True)
        self.wait(lambda s: s.state == 'paused')
        p.seek(.84)
        self.wait(lambda s: s.state == 'paused' and s.video_index == 42)
        p.pause(False)
        tail = self.wait(lambda s: s.state == 'ended')
        self.assertEqual((tail.video_index, tail.position), (49, 96000))
        self.assertFalse(p._processes)

    @unittest.skipUnless(os.name == 'nt', 'Windows desktop + WSL')
    def test_multi_slice_seek_then_switch_during_playback(self):
        p = self.player = Transport()
        self.addCleanup(p.close)
        p.load(ROOT/'tests/fixtures/Twilight-Slices.mp4', 0, True, True)
        self.wait(lambda s: s.state == 'paused' and s.video_index == 0)
        p.seek(121/192)
        expected = self.wait(lambda s: s.video_index == 121).image.tobytes()
        p.pause(False)
        self.wait(lambda s: s.video_index >= 125)
        p.pause(True)
        self.wait(lambda s: s.state == 'paused')
        p.seek(121/192)
        self.assertEqual(self.wait(lambda s: s.video_index == 121).image.tobytes(), expected)
        p.pause(False)
        self.wait(lambda s: s.video_index >= 124)
        p.load(ROOT/'tests/fixtures/baseline.mp4', 0, True, True)
        resumed = self.wait(lambda s: s.state == 'paused' and s.video_index == 0)
        self.assertEqual(resumed.image.size, (320, 180))

    @unittest.skipUnless(os.name == 'nt', 'Windows desktop + WSL')
    def test_high_pyramid_display_order_and_resume(self):
        path = ROOT/'tests/fixtures/Twilight-High.mp4'
        track = inspect_track(path)
        self.assertEqual((track.seconds, track.fps, track.width, track.height), (8, 24, 480, 270))
        p = self.player = Transport()
        self.addCleanup(p.close)
        p.load(path, 0, True, True, start_frame=194000)
        a = self.wait(lambda s: s.state == 'paused' and s.video_index == 97)
        p.seek(1/192)
        b = self.wait(lambda s: s.state == 'paused' and s.video_index == 1)
        self.assertNotEqual(a.image.tobytes(), b.image.tobytes())
        p.seek(97/192)
        c = self.wait(lambda s: s.state == 'paused' and s.video_index == 97)
        self.assertEqual(a.image.tobytes(), c.image.tobytes())
        p.seek(.9375)
        self.wait(lambda s: s.state == 'paused' and s.video_index == 180)
        p.pause(False)
        moving = self.wait(lambda s: s.state == 'playing' and s.video_index > 181)
        self.assertEqual(moving.video_index, moving.position//2000)
        self.assertTrue(moving.muted and not any(moving.pcm))
        self.assertEqual(self.wait(lambda s: s.state == 'ended').video_index, 191)

    def test_device_clock_not_producer_cursor(self):
        # Three distinct variable-duration samples. Producer is 100 ms ahead.
        data = bytearray()
        header = bytearray(HEADER.pack(b'RPV1', 80, 48, 2, 44100, 1, 3, 1000, 500))
        for i, pts in enumerate((0, 80, 300)):
            image = still(i)
            header.extend(ENTRY.pack(pts, len(data), len(image)))
            data.extend(image)
        with tempfile.TemporaryFile() as stream:
            stream.write(data)
            stream.flush()
            p = Presentation(BytesIO(header), stream)
            device = Mock()
            for played, expected in ((0,0), (3839,0), (3840,1), (14399,1), (14400,2)):
                device.played_frames.return_value = played
                producer = Snapshot('playing', played*44100//48000+4410, 22050, 44100)
                s = p.present(producer, device)
                self.assertEqual(s.video_index, expected)
                self.assertEqual(s.image.getpixel((12, 4))[0], expected*10)
            p.reset(3528)
            device.played_frames.return_value = 0
            self.assertEqual(p.present(Snapshot('paused', 3528, 22050, 44100), device).video_index, 1)

    def test_index_bounds_and_bad_image(self):
        header = HEADER.pack(b'RPV1', 80, 48, 2, 48000, 0, 1, 1, 1)
        with tempfile.TemporaryFile() as stream:
            stream.write(b'broken')
            stream.flush()
            for record in (b'', ENTRY.pack(0, 2, 5), ENTRY.pack(1, 0, 6)):
                with self.assertRaises(ValueError):
                    Presentation(BytesIO(header + record), stream)
            p = Presentation(BytesIO(header + ENTRY.pack(0, 0, 6)), stream)
            with self.assertRaises(ValueError):
                p.present(Snapshot('paused', 0, 48000, 48000))

    def wait(self, check, root=None):
        end = time.monotonic()+12
        while True:
            if root:
                root.update()
            s = self.player.snapshot()
            if s.state == 'error' or time.monotonic() > end:
                self.fail((s.state, s.error, s.position, s.video_index))
            if check(s):
                return s
            time.sleep(.005)

    @unittest.skipUnless(os.name == 'nt', 'Windows desktop + WSL')
    def test_silent_movie_and_raw_orientation(self):
        self.player = p = Transport()
        self.addCleanup(p.close)
        path = self.folder/'无音轨 & test.mov'
        path.write_bytes(mov([still(i) for i in range(10)], 80, 48, codec='png ', co64=True))
        track = inspect_track(path)
        self.assertEqual((track.channels, track.seconds, track.fps), (0, 1, 10))
        p.load(path, 41, False, True, start_frame=14400)
        s = self.wait(lambda s: s.state == 'paused')
        self.assertEqual((s.video_index, s.image.getpixel((0,0))), (3, (30,100,190)))
        p.seek(.6)
        self.wait(lambda s: s.video_index == 6)
        p.pause(False)
        s = self.wait(lambda s: s.state == 'ended')
        self.assertEqual(s.video_index, 9)
        self.assertIsNone(p._audio)
        for h in (2, -2):
            path = self.folder/f'rgb{h}.avi'
            frame = b'\xff\0\0\0' + b'\0\0\xff\0'
            path.write_bytes(avi([frame], 1, h, codec='DIB '))
            p.load(path, 0, True, True)
            s = self.wait(lambda s: s.state == 'paused')
            self.assertEqual(s.image.getpixel((0, 0)), (255,0,0) if h > 0 else (0,0,255))

    @unittest.skipUnless(os.name == 'nt', 'Windows desktop + WSL')
    def test_real_clock_pause_seek_and_mixed_queue(self):
        path = self.folder/'同步 01.avi'
        path.write_bytes(avi([still(i, 'JPEG') for i in range(20)], 80, 48, pcm=bytes(192000)))
        music = self.folder/'next.wav'
        with wave.open(str(music), 'wb') as f:
            f.setparams((1, 2, 48000, 48000, 'NONE', 'NONE'))
            f.writeframes(bytes(96000))
        root = tk.Tk()
        root.withdraw()
        app = Player(root, session_path=self.folder/'session.json')
        self.addCleanup(app.close)
        self.player = app.transport
        app.add([path, music])
        self.wait(lambda s: app.model.state == 'paused' and app.model.video_index == 0, root)
        self.assertEqual(app.queue.path.artist, 'Motion JPEG')
        app.act('picture')
        s = self.wait(lambda s: s.state == 'playing' and s.video_index >= 2, root)
        self.assertEqual(s.video_index, s.position//4800)
        self.assertTrue(self.player._audio)
        app.act('toggle')
        s = self.wait(lambda s: s.state == 'paused', root)
        self.assertGreater(s.position, 0)
        app.seek(.6)
        s = self.wait(lambda s: app.model.video_index == 12, root)
        self.assertEqual((s.position, s.state), (57600, 'paused'))
        self.assertLessEqual(abs(s.image.getpixel((5,5))[0]-120), 2)
        app.save()
        q, frame, skipped = Session.read(self.folder/'session.json').restore()
        self.assertEqual((frame, skipped, q.path.path), (57600, 0, path))
        app.act('toggle')
        self.wait(lambda s: s.video_index >= 15, root)
        self.wait(lambda s: app.queue.index == 1 and app.model.state == 'playing', root)
        self.assertIsNone(app.model.image)
        self.assertEqual(app.model.video_index, -1)

    @unittest.skipUnless(os.name == 'nt', 'Windows desktop + WSL')
    def test_layout_and_unsupported_codec(self):
        path = self.folder/'视频.mp4'
        path.write_bytes(mov([still(1)], 80, 48, codec='avc1'))
        tracks, errors = scan([path])
        self.assertTrue(errors and not tracks)
        path.write_bytes(mov([still(1)], 80, 48, codec='png '))
        q = Playlist([inspect_track(path)])
        m = Model(q, state='playing', image=Image.new('RGB', (80, 48), 'red'), video_index=0)
        view = View()
        view.render(m, 1100, 720)
        self.assertIn('fullscreen', view.hits)
        m.fullscreen = True
        m.controls_visible = False
        full = view.render(m, 1280, 720)
        self.assertEqual(full.getpixel((0, 360)), (0,0,0))
        self.assertEqual(full.getpixel((640,360)), (255,0,0))
        self.assertEqual(set(view.hits), {'picture'})
        m.fullscreen = False
        m.mini = True
        mini = view.render(m, 520, 158)
        self.assertEqual(mini.getpixel((60,60)), (255,0,0))


if __name__ == '__main__':
    unittest.main()
