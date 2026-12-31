"""Packaged-only health check. Hidden Tk, bundled core, local silence, no session."""
from pathlib import Path
import sys
import time


def run():
    import tkinter as tk
    import numpy
    import PIL
    from PIL import ImageTk
    from desktop.app import Player
    from desktop.transport import PORTABLE
    from desktop.win_audio import WaveOut

    app_dir = Path(__file__).resolve().parent
    runtime = app_dir.parent
    assert PORTABLE and sys.flags.isolated and sys.flags.no_site
    for module in (numpy, PIL, tk):
        assert Path(module.__file__).resolve().is_relative_to(runtime), module.__name__
    assert all(Path(p).resolve().is_relative_to(runtime) for p in sys.path), sys.path
    print('Isolated runtime:', sys.version.split()[0], 'Tk', tk.TkVersion,
          'NumPy', numpy.__version__, 'Pillow', PIL.__version__)
    root = tk.Tk()
    root.withdraw()
    player = Player(root)
    try:
        assert player.transport.backend == 'windows' and player.disconnect is not None
        def wait(condition):
            deadline = time.monotonic() + 15
            while not condition():
                root.update()
                if player.model.state == 'error' or time.monotonic() > deadline:
                    raise RuntimeError((player.model.message, player.model.state, player.frame))
                time.sleep(.01)

        files = [app_dir / 'samples' / ('silence.' + ext) for ext in ('wav', 'flac', 'mp3')]
        player.act('mute')
        player.add(files)
        wait(lambda: player.model.state == 'paused')
        assert [t.container for t in player.queue.paths] == ['WAV', 'FLAC', 'MP3']
        image = ImageTk.PhotoImage(player.view.render(player.model, 1100, 720), master=root)
        assert image.width() == 1100
        player.mini()
        assert player.view.render(player.model, 520, 158).size == (520, 158)
        player.mini()
        player.seek(.25)
        wait(lambda: player.frame == 12000)
        player.act('toggle')
        for row in range(3):
            wait(lambda: player.queue.index == row and player.model.state == 'playing'
                 and player.last.pcm)
            assert not any(player.last.pcm) and player.last.muted
            print('Silent PCM OK:', player.queue.path.container)
            if not row:
                player.act('toggle')
                wait(lambda: player.model.state == 'paused')
                player.seek(.5)
                wait(lambda: player.frame == 24000)
                player.act('toggle')
        wait(lambda: player.model.state == 'ended')
        player.clear()
        assert player.model.muted
        player.add([app_dir.parent.parent / 'Twilight.avi'])
        wait(lambda: player.model.state == 'paused' and player.last.image is not None)
        assert player.last.video_index == 0 and player.last.image.size == (800, 450)
        player.seek(.75)
        wait(lambda: player.last.video_index == 144)
        player.act('toggle')
        wait(lambda: player.last.video_index > 150)
        assert player.last.muted and not any(player.last.pcm)
        wait(lambda: player.model.state == 'ended')
        assert player.last.video_index == 191
        print('Video OK: AVI MJPEG, muted PCM, frames 0 / 144 / 191')
        player.clear()
        player.add([app_dir.parent.parent / 'Twilight.mp4'])
        wait(lambda: player.model.state == 'paused' and player.last.image is not None)
        assert player.queue.path.artist == 'H.264 + AAC-LC'
        assert player.last.video_index == 0 and player.last.image.size == (480, 270)
        player.seek(.625)
        wait(lambda: player.last.video_index == 120)
        player.seek(.5)
        wait(lambda: player.last.video_index == 96)
        player.act('toggle')
        wait(lambda: player.last.video_index >= 104)
        assert player.last.muted and not any(player.last.pcm)
        wait(lambda: player.model.state == 'ended')
        assert player.last.video_index == 191 and player.last.position == 384000
        print('AVC OK: H.264 + AAC-LC, muted, frames 0 / 120 / 96 / 191')
        for name in ('Twilight-High.mp4', 'Twilight-Slices.mp4'):
            player.clear()
            player.add([app_dir.parent.parent / name])
            wait(lambda: player.model.state == 'paused' and player.last.image is not None)
            assert player.last.video_index == 0 and player.last.image.size == (480, 270)
            for index in (121, 1, 181):
                player.seek(index/192)
                wait(lambda: player.last.video_index == index)
                assert player.last.position == index*2000
            player.act('toggle')
            wait(lambda: player.last.video_index >= 184)
            assert player.last.muted and not any(player.last.pcm)
            wait(lambda: player.model.state == 'ended')
            assert player.last.video_index == 191 and player.last.position == 384000
            print(name, 'OK: CABAC, B frames, frames 0 / 121 / 1 / 181 / 191')
        player.clear()
        player.add([app_dir.parent.parent / 'Twilight-MKV.mkv'])
        wait(lambda: player.model.state == 'paused' and player.model.caption == '日落前，我们离开了码头。')
        assert player.queue.path.container == 'MKV' and player.last.video_index == 0
        player.seek(.5)
        wait(lambda: player.last.video_index == 96 and player.model.caption == '看，船灯亮了。')
        player.view.render(player.model, 1100, 720)
        assert 'subtitles' in player.view.hits and 'load_subtitles' in player.view.hits
        player.act('subtitles')
        assert not player.model.caption
        player.add([app_dir.parent.parent / 'Twilight-English.ass'])
        wait(lambda: player.model.caption == 'Look, the lantern is lit.')
        player.seek(.9375)
        wait(lambda: player.last.video_index == 180 and player.model.caption.startswith('Follow that light'))
        player.act('toggle')
        wait(lambda: player.model.state == 'ended')
        assert player.last.video_index == 191 and player.last.position == 384000
        assert not player.model.caption and player.last.muted
        print('MKV OK: H.264 + AAC-LC, SRT auto-load, CC off, ASS replacement, frames 0 / 96 / 180 / 191')
        player.clear()
        player.add([app_dir.parent.parent / 'Twilight-Tracks.mkv'])
        wait(lambda: player.model.state == 'paused' and player.model.caption.startswith('日落前'))
        assert player.audio_number == 2 and player.subtitle_number == 5
        player.view.render(player.model, 1100, 720)
        assert 'tracks' in player.view.hits
        player.seek(.5)
        wait(lambda: player.last.video_index == 96 and player.model.caption == '看，船灯亮了。')
        player.act('subtitle_track')
        wait(lambda: player.model.caption == 'Look, the lantern is lit.')
        for number, rate in ((3, 48000), (4, 44100), (2, 48000), (3, 48000)):
            player.act('audio_track')
            wait(lambda: player.model.state == 'paused' and player.last.video_index == 96)
            assert player.audio_number == number and player.last.rate == rate
            assert player.last.position == 4*rate and player.frame == 192000
            assert player.last.muted and player.subtitle_number == 6
        player.seek(.9375)
        wait(lambda: player.last.video_index == 180)
        player.act('toggle')
        wait(lambda: player.last.video_index >= 184)
        assert player.last.muted and not any(player.last.pcm)
        wait(lambda: player.model.state == 'ended')
        assert player.last.video_index == 191 and player.last.position == 384000
        print('Tracks OK: AAC -> AC-3 -> PCM 44.1 -> AAC -> AC-3, embedded UTF-8/ASS, muted playback')
        player.clear()
        player.add([app_dir.parent.parent / name for name in ('Twilight-HEVC-Tracks.mkv', 'Twilight-HEVC.mp4')])
        wait(lambda: player.model.state == 'paused' and player.subtitle_number == 5)
        assert player.last.video_index == 0 and player.queue.path.artist == 'H.265 + AAC-LC'
        player.seek(.5)
        wait(lambda: player.last.video_index == 96 and player.model.caption == '看，船灯亮了。')
        picture = player.last.image.tobytes()
        player.act('audio_track')
        player.act('subtitle_track')
        wait(lambda: player.model.state == 'paused' and player.last.video_index == 96
             and player.model.caption == 'Look, the lantern is lit.')
        assert player.audio_number == 3 and player.last.image.tobytes() == picture
        player.seek(.9375)
        wait(lambda: player.last.video_index == 180)
        player.act('toggle')
        wait(lambda: player.queue.index == 1 and player.model.state == 'playing' and player.last.video_index >= 1)
        assert player.last.muted and not any(player.last.pcm) and not player.model.caption
        player.act('toggle')
        wait(lambda: player.model.state == 'paused')
        for index in (168, 24, 96, 180):
            player.seek(index/192)
            wait(lambda: player.last.video_index == index)
            if index == 96:
                assert player.last.image.tobytes() == picture
        player.act('toggle')
        wait(lambda: player.model.state == 'ended')
        assert player.last.video_index == 191 and player.last.position == 384000
        print('HEVC OK: MKV tracks, subtitles, MP4, equal frame 96, seek and end')
        for stem, codec in [('Twilight-B', 'H.265'), ('Twilight-10', 'H.265 Main 10'),
                            ('Twilight-Slices10', 'H.265 Main 10')]:
            player.clear()
            mkv = '.mkv' if stem == 'Twilight-Slices10' else '-Tracks.mkv'
            player.add([app_dir.parent.parent / (stem+suffix) for suffix in (mkv, '.mp4')])
            wait(lambda: player.model.state == 'paused' and player.subtitle_number == 5)
            assert player.queue.path.artist == codec+' + AAC-LC'
            player.seek(99/192)
            wait(lambda: player.last.video_index == 99 and player.model.caption == '看，船灯亮了。')
            picture = player.last.image.tobytes()
            player.act('audio_track')
            player.act('subtitle_track')
            wait(lambda: player.model.state == 'paused' and player.last.video_index == 99
                 and player.model.caption == 'Look, the lantern is lit.')
            assert player.audio_number == 3 and player.last.position == 198000
            assert player.last.image.tobytes() == picture and player.last.muted
            player.act('next')
            wait(lambda: player.queue.index == 1 and player.model.state == 'paused' and player.last.video_index == 0)
            assert player.queue.path.artist == codec+' + AAC-LC'
            for index in (171, 3, 123, 99, 183):
                player.seek(index/192)
                wait(lambda: player.last.video_index == index)
                if index == 99:
                    assert player.last.image.tobytes() == picture
            player.act('toggle')
            wait(lambda: player.model.state == 'ended')
            assert player.last.video_index == 191 and player.last.position == 384000
            print(stem, 'OK: frame 99, MKV AC-3/ASS, MP4 reordered seeks and end')
        # The same 10-bit grey steps use two transfer curves. Check the actual
        # displayed pixels, including after reloading the decoder on a seek.
        for name, label, grey in (('Color-PQ.mp4', 'PQ → SDR', 218),
                                  ('Color-HLG.mkv', 'HLG → SDR', 183)):
            player.clear()
            player.add([app_dir.parent.parent / name])
            wait(lambda: player.model.state == 'paused' and player.last.video_index == 0)
            assert player.model.color_label == label and player.last.image.size == (384, 216)
            for index in (48, 5):
                player.seek(index/72)
                wait(lambda: player.last.video_index == index)
                assert all(abs(value-grey) <= 5 for value in player.last.image.getpixel((216, 136)))
            print(name, 'OK: SDR preview and grey step after seeks')
        player.clear()
        player.add([app_dir.parent.parent / name for name in ('AVC-709-Full.mp4', 'AVC-709-Limited.mkv')])
        for row, label in enumerate(('BT.709 Full', 'BT.709')):
            if row:
                player.act('next')
            wait(lambda: player.queue.index == row and player.model.state == 'paused' and player.last.video_index == 0)
            assert player.model.color_label == label
            player.seek(.5)
            wait(lambda: player.last.video_index == 24)
            for x, target in ((24, 0), (216, 146), (360, 255)):
                assert all(abs(value-target) <= 4 for value in player.last.image.getpixel((x, 136)))
        print('AVC colour OK: full and limited BT.709, grey levels after seek')
        # Exercise the optimized paths on two small local
        # fixtures. Both are six pictures long and have no sound.
        for name, size in [('slices4.mp4', (1280, 720)), ('rows10.mp4', (1306, 738))]:
            player.clear()
            player.add([app_dir / 'samples' / name])
            wait(lambda: player.model.state == 'paused' and player.last.video_index == 0)
            assert player.last.image.size == size
            first = player.last.image.tobytes()
            player.seek(.5)
            wait(lambda: player.last.video_index == 3)
            assert player.last.image.tobytes() != first
            player.seek(0)
            wait(lambda: player.last.video_index == 0)
            assert player.last.image.tobytes() == first
            player.act('toggle')
            wait(lambda: player.model.state == 'ended')
            assert player.last.video_index == 5
            print(name, 'OK: parallel decode, backward seek and end')
    finally:
        player.close()
    assert not player.transport._thread.is_alive() and not player.transport._processes
    print('PASS: bundled ELF, Windows waveOut, hidden Tk, pause, seek, queue and shutdown')
