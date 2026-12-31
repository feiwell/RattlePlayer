"""Windows-only integration checks using the built Rattle ELF and silent PCM."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.transport import Transport
from mp3_vectors import silent_mp3


@unittest.skipUnless(os.name == 'nt', 'requires Windows + Ubuntu WSLg')
class TransportTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.player = Transport()
        self.addCleanup(self.player.close)

    def silent(self, rate):
        path = self.folder / f'静音 & 测试 {rate}.wav'
        with wave.open(str(path), 'wb') as out:
            out.setparams((2, 2, rate, rate * 2, 'NONE', 'NONE'))
            out.writeframes(bytes(rate * 8))
        return path

    def wait(self, state, predicate=lambda snapshot: True):
        deadline = time.monotonic() + 12
        while True:
            s = self.player.snapshot()
            if s.state == state and predicate(s):
                return s
            if s.state == 'error' or time.monotonic() > deadline:
                self.fail(f'Expected {state}, got {s.state} at {s.position}: {s.error}')
            time.sleep(0.01)

    def test_seek_pause_volume_mute_and_drain(self):
        p = self.player
        p.load(self.silent(44100), 33, True, True)
        s = self.wait('paused')
        self.assertEqual((s.frames, s.rate, s.volume, s.muted, s.pcm), (88200, 44100, 33, True, b''))
        p.volume(77)
        p.mute(False)
        p.seek(0.375)
        self.wait('paused', lambda s: s.position == 33075 and s.volume == 77 and not s.muted)
        p.pause(False)
        s = self.wait('playing', lambda s: bool(s.pcm))
        self.assertEqual(s.pcm, bytes(3840))
        p.pause(True)
        s = self.wait('paused')
        self.assertGreater(s.position, 33075)
        p.seek(0.9)
        self.wait('paused', lambda s: s.position == 79380)
        p.pause(False)
        self.assertEqual(self.wait('ended').position, 88200)

    def test_mp3_resume_seek_and_drain(self):
        path = self.folder / '静音 断点.mp3'
        path.write_bytes(silent_mp3(80))
        self.player.load(path, 35, False, True, start_frame=48000)
        state = self.wait('paused')
        self.assertEqual((state.position, state.frames, state.rate), (48000, 92160, 48000))
        self.player.seek(.75)
        self.wait('paused', lambda s: s.position == 69120)
        self.player.pause(False)
        self.assertEqual(self.wait('playing', lambda s: bool(s.pcm)).pcm, bytes(3840))
        self.assertEqual(self.wait('ended').position, 92160)

    def test_error_switch_stop_close(self):
        p = self.player
        invalid = self.folder / 'bad.wav'
        invalid.write_bytes(b'bad')
        p.load(invalid, 50, False, False)
        self.assertTrue(self.wait('error').error)
        first, second = self.silent(96000), self.silent(48000)
        p.load(first, 100, False, False)
        self.wait('playing', lambda s: bool(s.pcm))
        p.load(second, 25, True, True)
        self.assertEqual(self.wait('paused').rate, 48000)
        p.stop()
        self.assertEqual(p.snapshot().state, 'idle')
        p.load(first, 60, False, True)
        p.load(second, 70, True, True)
        self.assertEqual(self.wait('paused').volume, 70)
        p.close()
        self.assertFalse(p._thread.is_alive())
        self.assertFalse(p._processes)


if __name__ == '__main__':
    unittest.main()
