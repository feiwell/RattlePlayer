"""Local cover artwork, vinyl and a stereo spectrum driven by the output PCM."""
from functools import lru_cache
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageFont


@lru_cache(maxsize=128)
def font(size, bold=False, latin=False):
    face = ('segoeui.ttf', 'seguisb.ttf') if latin else ('msyh.ttc', 'msyhbd.ttc')
    return ImageFont.truetype(face[bool(bold)], size)


@lru_cache(maxsize=1)
def default_art():
    # A procedural record sleeve, never a fake track or a network dependency.
    n = 800
    rng = np.random.default_rng(81)
    y, x = np.mgrid[0:n, 0:n] / n
    def tint(a, b, f):
        return np.array(a) + (np.array(b) - a) * np.clip(f, 0, 1)[..., None]
    pixels = tint([216, 62, 32], [255, 177, 91], y * 1.45 + x * .2)
    sun = (x - .62)**2 + (y - .395)**2 < .232**2
    pixels[sun] = tint([255, 234, 177], [255, 191, 100], y)[sun]
    colors = [(205, 76, 40), (164, 51, 33), (112, 40, 37), (66, 35, 39), (30, 29, 35), (19, 20, 25)]
    for i, color in enumerate(colors):
        ridge = .45 + .075 * i + .066 * np.sin(x[0] * 5.6 + i * 1.6)
        ridge += .11 * ((-1)**i) * (x[0] - .5)
        for f in (6, 13, 31, 74, 160, 400):
            ridge += np.interp(x[0], np.linspace(0, 1, f), rng.normal(0, .13 / f**.8, f))
        pixels[y > ridge] = color
    pixels += rng.normal(0, 5, (n, n, 1))
    art = Image.fromarray(np.clip(pixels, 0, 255).astype('uint8'))
    draw = ImageDraw.Draw(art)
    for i, h in enumerate((22, 42, 68, 44, 28)):
        draw.rounded_rectangle((49 + i*14, 78-h//2, 56+i*14, 78+h//2), 4, '#fff1ce')
    draw.text((47, 684), 'R A T T L E', font=font(42, True, True), fill='#ffdebd')
    draw.text((51, 744), 'L O C A L   S O U N D     /     0 1', font=font(16, True, True), fill='#f28b61')
    return art


@lru_cache(maxsize=4)
def vinyl(n):
    y, x = np.mgrid[0:n, 0:n] / n * 2 - 1
    r, phi = np.hypot(x, y), np.arctan2(y, x)
    lum = 13 + 58 * np.abs(np.cos(phi + 1.14))**13 + 17 * np.sin(phi*2 + 1)**12
    lum += 5 * np.sin(r * 635) + 3 * np.sin(r * 136)
    lum[(r > .957) | (np.abs(r - .72) < .006) | (np.abs(r - .51) < .005)] *= .52
    lum[r > .991] = 74
    rgba = np.stack([lum, lum+2, lum+6, np.clip((1-r)*n/2, 0, 1)*255], axis=2)
    image = Image.fromarray(np.clip(rgba, 0, 255).astype('uint8'))
    draw = ImageDraw.Draw(image)
    for radius, color in ((.34, '#111317'), (.32, '#da592d'), (.27, '#fe8648'), (.045, '#1a1b20')):
        a = int((1-radius)*n/2)
        draw.ellipse((a, a, n-a, n-a), color)
    return image


def sleeve(cover, size):
    side = int(size * 1.38)
    canvas = Image.new('RGBA', (side + 80, size + 80))
    disc = vinyl(round(size * .96))
    canvas.alpha_composite(disc, (side + 40 - disc.width, 40 + (size-disc.height)//2))
    mask = Image.new('L', (size, size))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size-1, size-1), size//27, fill=255)
    art = ImageOps.fit(cover if cover is not None else default_art(), (size, size), Image.Resampling.LANCZOS)
    shade = Image.new('L', canvas.size)
    shade.paste(mask, (45, 46))
    canvas.paste((0, 0, 0, 180), mask=shade.filter(ImageFilter.GaussianBlur(13)))
    canvas.paste(art, (40, 40), mask)
    return canvas


class Spectrum:
    def __init__(self, bands=56):
        self.edges = np.unique(np.round(np.geomspace(1, 420, bands+1)).astype(int))
        self.level = np.zeros(len(self.edges)-1)
        self.window = np.hanning(1024)[:, None]

    def update(self, pcm):
        signal = np.zeros((1024, 2))
        if pcm:
            samples = np.frombuffer(pcm, '<i2').reshape(-1, 2)[-1024:]
            signal[:len(samples)] = samples / 32768.0
        power = np.abs(np.fft.rfft(signal * self.window, axis=0)).max(axis=1) / 256
        peaks = np.maximum.reduceat(power, self.edges)[:-1]
        target = np.clip(1 + np.log10(np.maximum(peaks, 1e-5)) / 3.4, 0, 1)
        self.level = np.maximum(target, self.level * .79)
        return self.level
