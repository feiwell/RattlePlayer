"""Build a local, original A/V alignment clip. Never plays or opens a device."""
from io import BytesIO
from pathlib import Path
import math
import sys
import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'tests'))
from desktop.art import font
from video_vectors import avi


def frame(i, fps, seconds):
    t = i/fps
    y = np.arange(450)[:, None, None]
    sky = np.clip(y/285, 0, 1)
    rgb = (1-sky) * [28, 30, 66] + sky * [247, 123, 84]
    picture = Image.fromarray(np.repeat(rgb.astype('uint8'), 800, axis=1))
    d = ImageDraw.Draw(picture)
    for j in range(50):
        x = (j*337-int(t*4)) % 800
        h = (j*j*31) % 143
        d.point((x, h), '#f9c5ab')
    sx = int(380 + 140 * t/seconds)
    sy = round(211 - 36*math.sin(math.pi*t/seconds))
    d.ellipse((sx-70, sy-70, sx+70, sy+70), '#ffdc99')
    for k, shade in enumerate(('#ae555c', '#723d59', '#412e4d')):
        points = []
        for x in range(0, 805, 4):
            a = x + t*(8 + k*16) + 200*k
            height = 215 + k*26 + 38*math.sin(a/93) + 17*math.sin(a/28) + 4*math.sin(a/9)
            points.append((x, int(height)))
        d.polygon(points+[(800, 450), (0, 450)], shade)
    d.rectangle((0, 298, 800, 450), '#2b2646')
    for j in range(75):
        x = int(sx + math.sin(j*241.3+t*2)*(j*.97+12))
        half = int(8 + 13*math.sin(t*3.4+j*.84)**2)
        d.line((x-half, 298+j, x+half, 298+j), '#d67563' if j%3 else '#f9ac74')
    for j in range(6):
        x = int(770 - 64*t + 28*j) % 910 - 60
        h = 98 + j*8 + 17*math.sin(t+j*.5)
        dy = math.sin(t*6+j)*5
        d.line((x-8, h+dy, x, h+3, x+8, h+dy), '#211e35', 2)
    # A bright light and a low-level tone start together on each whole second.
    x = int(75+650*t/seconds)
    d.polygon([(x-38, 326), (x+41, 326), (x+29, 336), (x-25, 336)], '#111627')
    d.rectangle((x-15, 315, x+15, 326), '#14182b')
    d.rectangle((x-11, 318, x+9, 322), '#ffe0a8')
    d.line((x, 295, x, 316), '#111627', 3)
    if i % fps < fps//5:
        r = 8+(i % fps)*3
        d.ellipse((x-r, 295-r, x+r, 295+r), outline='#ffe9b9', width=2)
        d.ellipse((x-5, 290, x+5, 300), '#ffefcb')
    d.text((32, 27), 'R A T T L E    /    0 1', font=font(16, True, True), fill='#ffeece')
    d.text((32, 52), '暮色航线', font=font(36, True), fill='#fff1de')
    d.text((768, 36), f'{int(t):02d} : {i%fps:02d}   /   {fps} FPS', font=font(16, True, True), fill='#fff1de', anchor='rm')
    d.line((36, 403, 764, 403), '#67536b', 2)
    d.line((36, 403, 36+728*t/seconds, 403), '#ff9964', 3)
    for j in range(seconds+1):
        x = int(36 + 728*j/seconds)
        d.ellipse((x-4, 399, x+4, 407), '#ffad70' if t >= j else '#93809b')
    out = BytesIO()
    picture.save(out, format='JPEG', quality=88)
    return out.getvalue()


def demo(seconds=8, fps=24):
    samples = np.arange(48000)/48000
    envelope = np.minimum(samples*150, 1)*np.exp(-samples*8)
    sound = b''.join((np.sin(2*math.pi*f*samples)*envelope*1100).round().astype('<i2').tobytes()
                     for f in ([392, 494, 587, 740, 659, 587, 494, 440]*2)[:seconds])
    return avi([frame(i, fps, seconds) for i in range(fps*seconds)], 800, 450, fps, sound)


if __name__ == '__main__':
    (ROOT/'build').mkdir(exist_ok=True)
    (ROOT/'build'/'Twilight.avi').write_bytes(demo())
