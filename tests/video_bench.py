"""Time muted Windows playback using the current WSL build, without opening Tk.

    python tests/video_bench.py tests/fixtures/Twilight-High.mp4 --render

Observed frames are distinct indices sampled from Transport, not counts of
decoded pictures or monitor refreshes. Probe and initial pause are not timed
as playback. Optional rendering draws each new observation at source size.
"""
import argparse
import math
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop.transport import Transport
from desktop.video import PLANAR, probe


def measure(path, render):
    info = probe(path)
    if not info.channels:
        raise ValueError('A video with an audio track is required for waveOut timing')
    duration = info.duration / info.scale
    # Matroska pixel crop is applied after RGB conversion. The probe
    # describes full planes, and the first displayed image fixes the crop.
    cropped = path.suffix.lower() == '.mkv' and info.codec in PLANAR
    visible = None if cropped else (info.width, info.height)
    if render:
        from desktop.media import inspect_track
        from desktop.view import Model, View
        from scripts.playlist import Playlist
        view = View()
        model = Model(Playlist([inspect_track(path)]), muted=True, volume=0,
                      fullscreen=True, controls_visible=False)

    player = Transport(backend='windows')
    try:
        loaded = time.perf_counter()
        player.load(path, 0, muted=True, paused=True)
        deadline = loaded + 30
        start = None
        previous = -1
        observed = 0
        gaps = []
        draws = []
        while True:
            s = player.snapshot()
            now = time.perf_counter()
            if s.state == 'error':
                raise RuntimeError(s.error)
            if now > deadline:
                raise TimeoutError(f'{s.state}: video={s.video_index}, audio={s.position}')
            if s.state == 'loading':
                time.sleep(.002)
                continue
            if not s.muted or s.volume or any(s.pcm):
                raise RuntimeError('Expected muted playback and zero PCM')
            if s.video_index < previous or s.video_index >= info.count:
                raise RuntimeError(f'Unexpected frame index {previous} -> {s.video_index}')
            if s.video_index != previous:
                if s.image is None:
                    raise RuntimeError('Missing picture')
                if visible is None:
                    w, h = s.image.size
                    if not (0 < w <= info.width and 0 < h <= info.height):
                        raise RuntimeError('Invalid cropped picture dimensions')
                    visible = (w, h)
                if s.image.size != visible:
                    raise RuntimeError('Missing or incorrectly sized picture')
                if observed:
                    gaps.append(now - last)
                last = now
                previous = s.video_index
                observed += 1
                if render:
                    model.image, model.video_index, model.state = s.image, s.video_index, s.state
                    model.display_ratio = s.display_ratio
                    before = time.perf_counter()
                    view.render(model, info.width, info.height)
                    draws.append(time.perf_counter()-before)
            if start is None:
                if s.state != 'paused' or s.position != 0 or previous != 0:
                    raise RuntimeError('Expected a paused first frame at time zero')
                startup = now - loaded
                start = last = time.perf_counter()
                deadline = start + 5 * duration + 15
                player.pause(False)
            elif s.state == 'ended':
                elapsed = time.perf_counter() - start
                if previous != info.count - 1 or s.position != info.frames:
                    raise RuntimeError(f'Incomplete playback: video={previous}, audio={s.position}')
                # Separate the gap after resume from steady-state cadence.
                # Nearest-rank p95 also works on a single sample.
                steady = sorted(gaps[1:])
                p95 = steady[math.ceil(.95*len(steady))-1] if steady else 0
                draw_ms = 1000*sum(draws)/len(draws) if draws else 0
                print(f'{path.name}: {info.width}x{info.height}, waveOut muted, render={render}, '
                      f'visible={visible[0]}x{visible[1]}, '
                      f'startup={startup:.3f}s, playback={elapsed:.3f}s/{duration:.3f}s, '
                      f'observed={observed}/{info.count}, max_gap={1000*max(gaps,default=0):.1f}ms, '
                      f'first_gap={1000*(gaps[0] if gaps else 0):.1f}ms, '
                      f'steady_p95={1000*p95:.1f}ms, steady_max={1000*max(steady,default=0):.1f}ms, '
                      f'mean_render={draw_ms:.2f}ms, '
                      f'last_index={previous}, audio={s.position}/{info.frames}')
                return
            time.sleep(.002)
    finally:
        player.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path)
    parser.add_argument('--render', action='store_true', help='include off-screen full-screen rendering')
    args = parser.parse_args()
    measure(args.path.resolve(), args.render)
