"""Convert packed 4:2:0 planes to an RGB8 desktop preview using the SPS VUI."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from PIL import Image


@dataclass(frozen=True)
class Color:
    full: int = 0
    primaries: int = 2
    transfer: int = 2
    matrix: int = 2

    def __post_init__(self):
        codes = self.primaries, self.transfer, self.matrix
        if self.full not in (0, 1) or not all(0 <= v <= 255 for v in codes):
            raise ValueError('视频色彩标记超出范围')


# H.273 matrix coefficients (Kr, Kb). Codes 5, 6 and the fallback use BT.601.
_MATRIX = {1: (.2126, .0722), 9: (.2627, .0593)}
# D65 linear RGB, inverse of the BT.2087 conversion, before gamut clipping.
_TO_709 = np.array(((1.660491, -.587641, -.072850),
                    (-.124550, 1.132900, -.008350),
                    (-.018151, -.100579, 1.118730)), dtype=np.float32)
_PQ, _HLG = 16, 18
# ThreadPoolExecutor starts workers on first submission. Reuse them across
# frames and cap the process-wide number of colour workers even on a seek.
_WORKERS = 4
_POOL = ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix='Rattle RGB')


@lru_cache(maxsize=2)
def _hdr_tables(transfer):
    # Evaluate BT.2100 in double precision once. The first lookup takes
    # nonlinear RGB *after* the YCbCr matrix, never the Y plane alone.
    v = np.linspace(0, 1, 65536)
    if transfer == _PQ:
        p = v ** (32/2523)
        linear = 10000 * (np.maximum(p - 3424/4096, 0) /
                          (2413/128 - 2392/128*p)) ** (16384/2610)
    else:
        # HLG inverse OETF. Apply the luminance-dependent OOTF below.
        a = .17883277
        b = 1 - 4*a
        c = .5 - a*np.log(4*a)
        linear = np.where(v <= .5, v*v/3, (np.exp((v-c)/a)+b)/12)
    srgb = np.where(v <= .0031308, 12.92*v, 1.055*v**(1/2.4) - .055)
    return linear.astype(np.float32), (255*srgb + .5).astype(np.uint8)


def _lookup(table, values):
    values *= 65535
    values += .5
    np.clip(values, 0, 65535, out=values)
    return table[values.astype(np.uint16)]


def _hdr(rgb, transfer, wide, tables):
    decode, encode = tables
    linear = _lookup(decode, rgb)
    kr, kb = _MATRIX[9 if wide else 1]
    r, g, b = linear
    light = kr*r + (1-kr-kb)*g + kb*b
    # A static, luminance-based Reinhard curve L/(L+80), with L in cd/m².
    # For HLG assume 1000 cd/m² peak, zero black and system gamma 1.2.
    # Fold the HLG gain and tone scale together to avoid dividing by black.
    if transfer == _HLG:
        gain = 1000 * light**.2
        scale = gain / (80 + gain*light)
    else:
        scale = 1 / (80 + light)
    if wide:
        # The decode lookup consumed rgb. Reuse its strip for the matrix.
        linear = np.einsum('ij,jk->ik', _TO_709, linear, out=rgb)
    linear *= scale
    return _lookup(encode, linear)


def draw_ranges(draw, width, height):
    """Split on chroma-row boundaries and wait for all worker results."""
    if width*height >= 512*1024:
        boundaries = [i*(height//2)//_WORKERS for i in range(_WORKERS+1)]
        for _ in _POOL.map(draw, boundaries, boundaries[1:]):
            pass
    else:
        draw(0, height//2)


def image(raw, width, height, depth, color=Color()):
    """Return RGB8 from tightly packed I420 or low-bit yuv420p10le."""
    n = width * height
    if (width <= 0 or height <= 0 or width % 2 or height % 2 or depth not in (8, 10)
            or len(raw) != n*3 // (2 if depth == 8 else 1)):
        raise ValueError('YUV 画面尺寸、位深或长度错误')
    samples = np.frombuffer(raw, dtype='u1' if depth == 8 else '<u2')
    if depth == 10 and samples.max() > 1023:
        raise ValueError('10 位 YUV 样本超出范围')
    y = samples[:n].reshape(height, width)
    u, v = samples[n:].reshape(2, height//2, width//2)
    step = 1 << (depth-8)
    if color.full:
        black, y_span, c_span = 0, (1 << depth)-1, (1 << depth)-1
    else:
        black, y_span, c_span = 16*step, 219*step, 224*step
    kr, kb = _MATRIX.get(color.matrix, (.299, .114))
    kg = 1 - kr - kb
    hdr = color.transfer in (_PQ, _HLG)
    wide = color.primaries == 9 or (hdr and color.primaries == 2 and color.matrix == 9)

    # One chroma sample covers two columns on each of two luma rows.
    # Bound working storage by the strip size, including for UHD frames.
    rows = min(16 if hdr or wide else 32, height//2)
    tables = _hdr_tables(color.transfer) if hdr else None
    out = np.empty((3, height, width), dtype=np.uint8)

    def draw(begin, stop):
        full = np.empty((rows, width), dtype=np.float32)
        planes = np.empty((3, rows*2*width), dtype=np.float32)
        for start in range(begin, stop, rows):
            end = min(start+rows, stop)
            count = end-start
            luma = y[2*start:2*end].astype(np.float32).reshape(count, 2, width)
            luma -= black
            luma *= 1/y_span
            cb = (u[start:end].astype(np.float32) - 128*step) * (2*(1-kb)/c_span)
            cr = (v[start:end].astype(np.float32) - 128*step) * (2*(1-kr)/c_span)
            rgb = planes[:, :count*2*width]
            for channel, offset in zip(rgb, (cr, cb*(-kb/kg) + cr*(-kr/kg), cb)):
                full[:count, ::2] = full[:count, 1::2] = offset
                np.add(luma, full[:count, None, :], out=channel.reshape(luma.shape))
            if hdr:
                rgb = _hdr(rgb, color.transfer, wide, tables)
            else:
                np.clip(rgb, 0, 1, out=rgb)
                if wide:
                    # Ideal zero-black SDR display gamma, in both directions.
                    rgb **= 2.4
                    rgb = np.einsum('ij,jk->ik', _TO_709, rgb)
                    np.clip(rgb, 0, 1, out=rgb)
                    rgb **= 1/2.4
                rgb *= 255
                rgb += .5
            out[:, 2*start:2*end] = rgb.reshape(3, count*2, width)

    # Divide on chroma-row boundaries. Each worker owns its scratch space
    # and writes disjoint rows. einsum avoids nested BLAS thread pools.
    draw_ranges(draw, width, height)
    # Map the contiguous L planes without copying and interleave once in Pillow.
    return Image.merge('RGB', tuple(Image.fromarray(channel) for channel in out))
