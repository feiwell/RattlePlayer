"""Exercise the large-picture display worker without WSL or a sound card."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import struct
import sys
from threading import Condition, Event, current_thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop import transport, video


class Frames:
    """Echo --frames commands and encode their index in the luma plane."""
    def __init__(self):
        self.commands = []
        self.threads = set()
        self.fail = None

    def write(self, raw):
        self.commands.append(struct.unpack('<I', raw)[0])

    def flush(self):
        pass

    def read(self, size):
        cmd = self.commands[-1]
        if cmd in (0xfffffffc, 0xfffffffb):
            return (struct.pack('<II', cmd, 36) if size == 8 else
                    struct.pack('<4BQQ4I', 0, 2, 2, 2, 1, 1, 0, 0, 0, 0))
        self.threads.add(current_thread())
        return b'' if cmd == self.fail else struct.pack('<II', cmd, 6)

    def readinto(self, data):
        i = self.commands[-1] & ~(1 << 30)
        data[:] = bytes([16+20*i]*4 + [128, 128])
        return len(data)


class VideoClockTest(unittest.TestCase):
    def setUp(self):
        # Eight 60 Hz pictures at 800 device samples per frame. Planar
        # pictures arrive over the command pipe, not via the indexed file.
        header = video.HEADER.pack(b'RPV1', 2, 2, 5, 48000, 2, 8, 60, 8)
        entries = b''.join(video.ENTRY.pack(i, 0, 1) for i in range(8))
        stream = Path(__file__).open('rb')
        self.addCleanup(stream.close)
        self.display = video.Presentation(BytesIO(header+entries), stream)
        self.pipe = Frames()
        proc = SimpleNamespace(stdin=self.pipe, stdout=self.pipe)
        self.reader = self.display.decoder = video.AvcReader(proc, self.display.info)
        self.addCleanup(self.reader.close)
        # Select the UHD path with a tiny payload and no extra preview.
        self.reader.converter.shutdown()
        self.reader.converter = None
        self.reader.ahead = 0
        self.device = SimpleNamespace(played_frames=lambda: self.played)
        self.played = 0
        self.show(0, 'paused')

    def show(self, played, state='playing', producer=6400, **options):
        self.played = played
        status = transport.Snapshot(state, producer, 6400, 48000)
        return self.display.present(status, self.device, **options)

    def frame(self, snapshot, index):
        self.assertEqual(snapshot.video_index, index)
        self.assertEqual(snapshot.image.getpixel((0, 0)), (round(20*index*255/219),)*3)

    def idle(self):
        self.assertIsNone(self.reader.inflight)
        self.assertIsNone(self.reader.spare)
        self.assertFalse(self.reader.pending)

    def hold_conversion(self):
        started, release = Event(), Event()
        self.addCleanup(release.set)
        convert = self.reader._convert

        def delayed(raw):
            self.display_thread = current_thread()
            started.set()
            if not release.wait(5):
                raise TimeoutError('display worker blocked the clock')
            return convert(raw)

        self.reader._convert = delayed
        self.frame(self.show(0), 0)
        self.assertTrue(started.wait(5))
        return release

    def test_ready_picture_waits_for_device_and_producer(self):
        self.frame(self.show(0), 0)
        job = self.reader.inflight
        image = job.result(timeout=5)
        self.frame(self.show(799), 0)
        self.frame(self.show(800, producer=799), 0)
        self.assertIs(self.reader.inflight, job)
        shown = self.show(800)
        self.frame(shown, 1)
        self.assertIs(shown.image, image)
        self.assertEqual(self.reader.target, 2)

    def test_slow_picture_does_not_block_or_queue_every_missed_frame(self):
        release = self.hold_conversion()
        job = self.reader.inflight
        for sample in (800, 1600, 4000):
            shown = self.show(sample)
            self.assertEqual(shown.position, sample)
            self.frame(shown, 0)
            self.assertIs(self.reader.inflight, job)
            self.assertFalse(job.done())
        release.set()
        job.result(timeout=5)
        self.frame(self.show(4000), 1)
        self.assertEqual(self.reader.target, 5)
        self.reader.inflight.result(timeout=5)
        self.assertEqual(self.pipe.commands, [0xfffffffc, 0, 1, 5])
        self.frame(self.show(4000), 5)

    def test_pause_before_and_at_target_drops_prefetch(self):
        self.reader.ahead = 1
        for sample in (0, 800):
            self.frame(self.show(0), 0)
            image = self.reader.inflight.result(timeout=5)
            self.reader.pending[2].result(timeout=5)
            # The UI pause request can arrive before the core changes state.
            shown = self.show(sample, allow_prefetch=False)
            self.frame(shown, sample//800)
            if sample:
                self.assertIs(shown.image, image)
            self.idle()
            self.assertIs(self.show(sample, 'paused').image, shown.image)
            self.idle()

    def test_pending_read_drains_before_seek_to_same_number(self):
        started, release = Event(), Event()
        self.addCleanup(release.set)
        read = self.pipe.readinto

        def delayed(data):
            if self.pipe.commands[-1] == 2 and not started.is_set():
                started.set()
                if not release.wait(5):
                    raise TimeoutError('pause waited for a discarded prefetch')
                data[:] = bytes(len(data))  # Distinguish this old reply.
                return len(data)
            return read(data)

        self.reader.ahead = 1
        self.pipe.readinto = delayed
        self.show(0)
        self.reader.inflight.result(timeout=5)
        self.assertTrue(started.wait(5))
        stale = self.reader.pending[2]
        self.frame(self.show(800, 'paused'), 1)
        self.idle()
        self.display.reset(1600)
        self.assertFalse(stale.done())
        release.set()
        self.frame(self.show(0, 'paused'), 2)
        self.assertTrue(stale.done())
        self.assertEqual(self.pipe.commands.count(2), 2)
        self.idle()

    def test_error_reported_only_when_due(self):
        self.pipe.fail = 1
        self.show(0)
        self.assertIsInstance(self.reader.inflight.exception(timeout=5), ValueError)
        self.frame(self.show(799), 0)
        with self.assertRaisesRegex(ValueError, '第 2 帧'):
            self.show(800)
        self.assertIsNone(self.reader.inflight)
        self.display.reset(0)
        self.show(0, 'paused')
        self.show(0)
        self.assertIsInstance(self.reader.inflight.exception(timeout=5), ValueError)
        self.display.reset(4000)
        self.frame(self.show(0, 'paused'), 5)
        self.idle()

    def test_seek_and_final_ignore_unrelated_completed_images(self):
        self.reader.ahead = 1
        self.show(0)
        old = self.reader.inflight.result(timeout=5)
        self.display.reset(3200)
        self.idle()
        after = self.show(0)
        self.frame(after, 4)
        self.assertIsNot(after.image, old)
        self.show(0)
        self.reader.inflight.result(timeout=5)
        final = self.show(0, final=True)
        self.assertEqual(final.position, 6400)
        self.frame(final, 7)
        self.idle()

    def test_close_joins_display_and_pipe_workers(self):
        self.reader.ahead = 1
        release = self.hold_conversion()
        self.reader.pending[2].result(timeout=5)
        with ThreadPoolExecutor(max_workers=1) as pool:
            closing = pool.submit(self.reader.close)
            release.set()
            closing.result(timeout=5)
        self.idle()
        self.assertEqual(len(self.pipe.threads), 1)
        self.assertFalse(self.display_thread.is_alive())
        self.assertFalse(any(t.is_alive() for t in self.pipe.threads))

    def test_lookahead_command_threshold_and_error_number(self):
        # Return EOF before allocating a large payload. The diagnostic must
        # still identify the original frame, without the command flag.
        limit = 2*1024*1024
        for size, playing, command in ((limit-1, True, 3), (limit, False, 3),
                                       (limit, True, (1 << 30) | 3)):
            with self.subTest(size=size, playing=playing):
                info = SimpleNamespace(picture_bytes=size, width=3840, height=2160, codec=5)
                proc = SimpleNamespace(stdin=self.pipe, stdout=self.pipe)
                reader = video.AvcReader.connect(lambda: proc, info)
                self.addCleanup(reader.close)
                self.assertEqual(self.pipe.commands[-1], 0xfffffffb if size >= limit else 0xfffffffc)
                self.pipe.fail = command
                reader._request(3, playing)
                with self.assertRaisesRegex(ValueError, '第 4 帧'):
                    reader.pending.pop(3).result(timeout=5)
                self.assertEqual(self.pipe.commands[-1], command)

    def pump_args(self, position, reply, *, paused=False):
        request = transport._Request(Path('movie.mp4'), 100, False, paused)
        bridge = SimpleNamespace(_request=request, _audio=self.device, _changed=Condition())
        player = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(reply), wait=lambda timeout: 0)
        status = transport.Snapshot('playing', position, 6400, 48000)
        self.device.full = lambda: False
        self.device.pause = Mock()
        self.device.reset = Mock()
        self.device.drain = Mock()
        return bridge, request, player, status, self.display

    def test_pump_pause_precedes_stalled_prefetch(self):
        release = self.hold_conversion()
        job = self.reader.inflight
        reply = transport.HEADER.pack(960, 6400, 48000, 0, 100, 1)
        args = self.pump_args(960, reply, paused=True)
        bridge, request, player, *_ = args
        paused = Event()
        self.device.pause.side_effect = lambda value: paused.set() if value else None
        with ThreadPoolExecutor(max_workers=1) as pool:
            pump = pool.submit(transport.Transport._pump, *args)
            try:
                self.assertTrue(paused.wait(2), 'device pause blocked behind RGB conversion')
                self.assertFalse(job.done())
            finally:
                with bridge._changed:
                    bridge._request = None
                    bridge._changed.notify_all()
                release.set()
            pump.result(timeout=2)
        self.device.pause.assert_called_once_with(True)
        self.assertEqual(player.stdin.getvalue(), b' q')

    def test_pump_seek_while_resuming_resets_audio_before_restart(self):
        # A paused device may still own PCM from the previous position.
        # Keep it paused through the jump, then release the empty queue.
        target = 3200
        reply = (transport.HEADER.pack(target, 6400, 48000, 0, 100, 1)
                 + transport.HEADER.pack(target, 6400, 48000, 0, 100, 0))
        bridge, request, player, _, display = self.pump_args(960, reply)
        status = transport.Snapshot('paused', 960, 6400, 48000)
        request.seek = .5
        events = []

        def pause(value):
            events.append(('pause', value))
            bridge._request = None

        self.device.reset.side_effect = lambda: events.append('reset')
        self.device.pause.side_effect = pause
        transport.Transport._pump(bridge, request, player, status, display)
        self.assertEqual(player.stdin.getvalue(), struct.pack('<cI', b'j', target) + b' q')
        self.assertEqual(events, ['reset', ('pause', False)])
        self.assertEqual(display.origin, target)
        self.assertIsNone(request.seek)

    def test_pump_stop_precedes_stalled_prefetch(self):
        release = self.hold_conversion()
        # Stop supersedes a pending pause. The caller joins workers later.
        args = self.pump_args(960, b'', paused=True)
        bridge, request, player, *_ = args
        bridge._request = None
        with ThreadPoolExecutor(max_workers=1) as pool:
            pump = pool.submit(transport.Transport._pump, *args)
            try:
                self.assertEqual(pump.result(timeout=2).state, 'idle')
                self.assertEqual(player.stdin.getvalue(), b'q')
            finally:
                release.set()

    def tail_args(self):
        # The producer exits after the last 400 samples. The audio device
        # still has time to play them and may receive a user command.
        self.show(6000, 'paused')
        reply = transport.HEADER.pack(6400, 6400, 48000, 1600, 100, 0) + bytes(1600)
        return self.pump_args(6000, reply)

    def test_pump_seek_during_audio_tail_reopens(self):
        args = self.tail_args()
        bridge, request, player, *_ = args

        def write(pcm):
            request.paused = True
            request.seek = .125

        self.device.write = write
        bridge._changed.wait = lambda timeout=None: setattr(self, 'played', 6400)
        # The worker will reopen the same file and perform the pending seek.
        self.assertIsNone(transport.Transport._pump(*args))
        self.assertEqual((request.seek, request.paused), (.125, True))
        self.assertEqual(player.stdin.getvalue(), b'.')
        self.device.drain.assert_not_called()

    def test_pump_pause_during_audio_tail(self):
        args = self.tail_args()
        bridge, request, player, *_ = args
        self.device.write = Mock()
        pauses = []
        self.device.pause.side_effect = pauses.append

        def tick(timeout=None):
            if request.paused:
                self.assertEqual(pauses, [True])
                self.assertEqual((bridge._latest.state, bridge._latest.position), ('paused', 6000))
                self.frame(bridge._latest, 7)
                request.paused = False
            elif not pauses:
                request.paused = True
            else:
                self.assertEqual(pauses, [True, False])
                self.played = 6400

        bridge._changed.wait = tick
        last = transport.Transport._pump(*args)
        self.assertEqual(pauses, [True, False])
        self.assertEqual((last.state, last.position), ('ended', 6400))
        self.assertEqual(player.stdin.getvalue(), b'.')
        self.device.drain.assert_called_once_with()
        self.frame(last, 7)

    def test_pump_samples_full_audio_queue_while_conversion_is_busy(self):
        release = self.hold_conversion()
        request = transport._Request(Path('movie.mp4'), 100, False, False)
        bridge = SimpleNamespace(_request=request, _audio=self.device, _changed=Condition())
        packets = bytearray()
        for start in range(0, 6400, 960):
            stop = min(start+960, 6400)
            pcm = bytes((stop-start)*4)
            packets += transport.HEADER.pack(stop, 6400, 48000, len(pcm), 100, 0) + pcm
        player = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(packets), wait=lambda timeout: 0)
        written = 0

        def tick(delay):
            self.assertTrue(0 < delay < .02)
            self.assertEqual((written, self.played), (960, 0))
            self.played = 800

        def write(pcm):
            nonlocal written
            if written == 960:
                # One device tick between PCM writes, with RGB still busy.
                self.assertEqual(bridge._latest.position, 800)
                self.frame(bridge._latest, 0)
                self.assertFalse(self.reader.inflight.done())
                release.set()
                self.reader.inflight.result(timeout=5)
            written += len(pcm)//4
            if written > 960:
                self.played = written

        self.device.full = lambda: written == 960 and self.played == 0
        self.device.write = write
        self.device.drain = Mock()
        first = transport.Snapshot('playing', 0, 6400, 48000)
        times = iter(1+i/1000 for i in range(100))
        with patch.object(transport, 'time', SimpleNamespace(monotonic=lambda: next(times), sleep=tick)):
            last = transport.Transport._pump(bridge, request, player, first, self.display)
        self.assertEqual((last.state, last.position, written), ('ended', 6400, 6400))
        self.assertEqual(player.stdin.getvalue(), b'.'*7)
        self.device.drain.assert_called_once_with()
        self.frame(last, 7)
        self.idle()


if __name__ == '__main__':
    unittest.main()
