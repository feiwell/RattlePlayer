"""Local Windows waveOut checks. The only samples ever submitted are zeros."""
import ctypes as ct
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.win_audio import WaveOut, _Format, _Header, _SLOTS, _unreleased


@unittest.skipUnless(os.name == 'nt', 'Windows waveOut only')
class WaveOutTest(unittest.TestCase):
    def setUp(self):
        self.sink = WaveOut()
        self.addCleanup(self.sink.close)

    def test_struct_layout_and_limits(self):
        self.assertEqual(ct.sizeof(_Format), 18)
        self.assertEqual(ct.sizeof(_Header), 48 if ct.sizeof(ct.c_void_p) == 8 else 32)
        for length in (0, 2, 5, 3844):
            with self.assertRaises(RuntimeError):
                self.sink.write(bytes(length))
        self.sink.drain()

    def test_driver_refuses_release_then_recovers(self):
        self.sink.pause(True)
        self.sink.write(bytes(3840))
        # Inject a driver error without actually freeing the pending header.
        with patch.object(self.sink._mm, 'waveOutReset', return_value=33):
            with self.assertRaises(OSError):
                self.sink.close()
            self.assertIn(self.sink, _unreleased)
            self.assertEqual(self.sink._prepared, _SLOTS)
            with self.assertRaises(RuntimeError):
                self.sink.write(bytes(4))
        self.sink.close()
        self.assertNotIn(self.sink, _unreleased)
        self.assertEqual(self.sink._prepared, 0)

    def test_silence_drain_and_reuse(self):
        for n in (4, 768, 3840, 3840, 2560, 3840, 3840, 3840, 4) * 2:
            self.sink.write(bytes(n))
            self.assertLessEqual(self.sink._count, _SLOTS)
        self.sink.drain()
        self.assertEqual(self.sink._count, 0)
        self.sink.write(bytes(4))
        self.sink.drain()

    def test_paused_reset_and_close(self):
        self.sink.pause(True)
        for _ in range(_SLOTS):
            self.assertFalse(self.sink.full())
            self.sink.write(bytes(3840))
        with patch.object(self.sink._kernel, 'WaitForSingleObject') as wait:
            self.assertTrue(self.sink.full())
            wait.assert_not_called()
        with self.assertRaises(RuntimeError):
            self.sink.drain()
        with self.assertRaises(RuntimeError):
            self.sink.write(bytes(3840))
        self.sink.reset()
        self.assertTrue(self.sink._paused)
        self.assertFalse(self.sink.full())
        self.assertEqual(self.sink._count, 0)
        self.sink.write(bytes(3840))
        self.sink.pause(False)
        self.sink.drain()
        self.sink.write(bytes(3840))
        self.sink.pause(True)
        self.sink.close()
        self.sink.close()
        self.assertFalse(self.sink._device.value)
        self.assertIsNone(self.sink._event)
        self.assertEqual(self.sink._prepared, 0)
        with self.assertRaises(RuntimeError):
            self.sink.write(bytes(4))


if __name__ == '__main__':
    unittest.main()
