"""Create non-repeating stereo sweep and filtered-noise fixtures, without playback.

Run on Windows with NumPy and an FFmpeg encoder that includes libmp3lame.
Use --resample on the resulting 44100 Hz files in tests/audio_bench.py.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import subprocess
import wave

import numpy as np


def generate(directory, ffmpeg, rate, seconds):
    directory.mkdir(exist_ok=True, parents=True)
    path = directory / f'signal-{rate}-{seconds}.wav'
    rng = np.random.default_rng(90236)
    with path.open('xb') as file, wave.open(file, 'wb') as wav:
        wav.setparams((2, 2, rate, 0, 'NONE', 'NONE'))
        for sec in range(seconds):
            t = (np.arange(rate) + sec*rate)/rate
            noise = rng.integers(-1500, 1501, (rate, 2), dtype=np.int32)
            samples = np.cumsum(noise, axis=0)
            samples[8:] -= samples[:-8].copy()
            for ch, (base, slope) in enumerate(((373, 46), (529, 69))):
                sweep = np.sin(2*np.pi*(base*t+slope*t*t))
                samples[:, ch] += np.rint(7200*sweep).astype('i4')
            wav.writeframesraw(samples.astype('<i2').tobytes())
    yield path
    for suffix, options in (
        ('.flac', ['-c:a', 'flac', '-compression_level', '5']),
        ('.mp3', ['-c:a', 'libmp3lame', '-q:a', '4', '-write_xing', '1', '-id3v2_version', '0']),
    ):
        dest = path.with_suffix(suffix)
        subprocess.run([ffmpeg, '-n', '-nostdin', '-v', 'error', '-i', path,
                        '-map', '0:a:0', *options, dest], check=True, timeout=180)
        yield dest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ffmpeg', required=True)
    parser.add_argument('--seconds', type=int, default=60)
    parser.add_argument('--rate', type=int, choices=(44100, 48000), default=44100)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    if not 1 <= args.seconds <= 600:
        parser.error('duration must be between 1 and 600 seconds')
    for media in generate(args.directory, args.ffmpeg, args.rate, args.seconds):
        print(media, media.stat().st_size, sha256(media.read_bytes()).hexdigest())
