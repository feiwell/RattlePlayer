"""Write a quiet 44.1 kHz stereo WAV to stdout: left, pause, right."""
import math
import struct
import sys
import wave


def tone():
    rate = 44100
    length = rate * 2 // 5
    gap = rate // 5
    fade = rate // 50
    pcm = bytearray(rate * 4)
    for offset, channel in ((0, 0), (length + gap, 1)):
        for i in range(length):
            gain = min(i, length - 1 - i, fade) / fade
            sample = round(1000 * gain * math.sin(2 * math.pi * 440 * i / rate))
            struct.pack_into('<h', pcm, 4 * (offset + i) + 2 * channel, sample)
    with wave.open(sys.stdout.buffer, 'wb') as wav:
        wav.setparams((2, 2, rate, rate, 'NONE', 'not compressed'))
        wav.writeframes(pcm)


if __name__ == '__main__':
    tone()
