"""Test the anonymous frame pipe against a local Python child, without WSL."""
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop import transport


@unittest.skipUnless(os.name == 'nt', 'Windows frame pipe')
class FramePipeTest(unittest.TestCase):
    def test_readinto_spans_multiple_pipe_buffers(self):
        # Output exceeds both the OS pipe quota and the Python reader buffer.
        raw = bytes(range(256)) * 4097
        cmd = [sys.executable, '-I', '-c',
               'import sys; sys.stdout.buffer.write(bytes(range(256)) * 4097)']
        with patch.object(transport, '_frame_pipe', wraps=transport._frame_pipe) as pipe:
            with transport._launch(cmd, 'frames', stdin=subprocess.PIPE,
                                   creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                with self.subTest('receive'):
                    data = bytearray(len(raw))
                    self.assertEqual(proc.stdout.readinto(data), len(raw))
                    self.assertEqual(data, raw)
                    self.assertEqual(proc.wait(timeout=5), 0)
                    self.assertEqual(proc.stdout.read(1), b'')
            pipe.assert_called_once()
            self.assertTrue(proc.stdout.closed)

    def test_launch_failure_releases_both_sides(self):
        reader, writer = BytesIO(), BytesIO()
        with patch.object(transport, '_frame_pipe', return_value=(reader, writer)):
            with patch.object(subprocess, 'Popen', side_effect=OSError):
                with self.assertRaises(OSError):
                    transport._launch([], 'frames')
        self.assertTrue(reader.closed)
        self.assertTrue(writer.closed)

    def test_allocation_failure_falls_back_and_other_modes_do_not_allocate(self):
        with patch.object(transport, '_frame_pipe', side_effect=OSError) as pipe:
            with patch.object(subprocess, 'Popen') as launch:
                for mode in ('frames', 'video', 'desktop', 'probe', 'tracks', 'sink'):
                    transport._launch([], mode)
                    want = subprocess.DEVNULL if mode == 'sink' else subprocess.PIPE
                    launch.assert_called_with([], stdout=want)
            pipe.assert_called_once()


if __name__ == '__main__':
    unittest.main()
