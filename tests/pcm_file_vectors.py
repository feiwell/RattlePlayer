"""Compare file FIR batches against the original serial stdin path."""

from pathlib import Path
import random
import struct
import subprocess
import tempfile

from check import fmt, chunk, riff


def check_pcm_fir(binary):
    cases = 0
    rng = random.Random(17872)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)/'FIR blocks.wav'

        def compare(data, frames, rate, *, invalid=False):
            nonlocal cases
            path.write_bytes(data)
            ref = subprocess.run([binary], input=data, capture_output=True, timeout=20)
            got = subprocess.run([binary, '--file', path], capture_output=True, timeout=20)
            assert ref.returncode == got.returncode == int(invalid)
            assert got.stdout == ref.stdout
            if not invalid:
                assert len(got.stdout) == (frames*48000+rate-1)//rate*4
            else:
                assert got.stdout and len(got.stdout) % 4 == 0
            cases += 1

        # Include the 640-output-frame packet at 11.025 kHz, downsampling,
        # and a second batch with a tail shorter than the FIR lookahead.
        for rate, channels, bits, frames in (
            (11025, 1, 24, 22051), (96000, 2, 32, 192063), (44100, 2, 16, 44100*13+17)
        ):
            payload = rng.randbytes(frames*channels*(bits//8))
            data = riff(fmt(channels,rate,bits)+chunk(b'LIST',b'odd')+chunk(b'data',payload))
            compare(data,frames,rate)
            # Stop inside an uncommitted bulk read or at an incomplete
            # final sample. Preserve exactly the complete serial packets.
            compare(data[:-frames],frames,rate,invalid=True)
            compare(data[:-2],frames,rate,invalid=True)

        frames = 2*44100+271
        raw = bytearray(struct.pack('<ff',0.75,-0.3125)*frames)
        head = fmt(2,44100,32,3)
        compare(riff(head+chunk(b'data',raw)),frames,44100)
        struct.pack_into('<f',raw,44100*8+4,float('nan'))
        compare(riff(head+chunk(b'data',raw)),frames,44100,invalid=True)
    print(f'{cases} WAV FIR file and fault cases passed: {binary.name}')


if __name__ == '__main__':
    import sys
    check_pcm_fir(Path(sys.argv[1]).resolve())
