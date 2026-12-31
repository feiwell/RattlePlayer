// H.264 §§8.3, 8.5: progressive 8-bit 4:2:0, raster slices, flat scaling lists.
// Plane coordinates are pixels. Coefficients and DC results are in raster order.

fn fits(len: usize, stride: usize, x: usize, y: usize, n: usize) -> bool {
    stride >= n && x <= stride - n && len / stride >= n && y <= len / stride - n
}

// Coordinates refer to the current plane; `side` is its macroblock width.
// When a slice starts mid-row, both edges may exist without the corner.
fn edges(stride: usize, x: usize, y: usize, side: usize, first: usize) -> (bool, bool, bool) {
    let cols = stride / side;
    let left = x != 0 && (y / side) * cols + (x - 1) / side >= first;
    let top = y != 0 && ((y - 1) / side) * cols + x / side >= first;
    let corner = left && top && ((y - 1) / side) * cols + (x - 1) / side >= first;
    (left, top, corner)
}

pub fn luma_edges(stride: usize, x: usize, y: usize, mode: usize, first: usize)
    -> Option<(bool, bool, bool)> {
    let (left, top, corner) = edges(stride, x, y, 16, first);
    if (!corner && (mode == 4 || mode == 5 || mode == 6))
        || (!top && (mode == 0 || mode == 3 || mode == 7))
        || (!left && (mode == 1 || mode == 8)) { return None; }
    Some((left, top, corner))
}

fn half(a: i32, b: i32) -> i32 {
    (a + b + 1) >> 1
}

fn quarter(a: i32, b: i32, c: i32) -> i32 {
    (a + 2 * b + c + 2) >> 2
}

// Edge arrays begin at the shared corner. For horizontal modes transpose
// the coordinates and exchange the edges instead of rotating the block.
fn vertical_right(top: &[i32; 10], left: &[i32; 10], i: usize, j: usize) -> i32 {
    if 2 * i >= j {
        let z = 2 * i - j;
        let k = z / 2;
        if z % 2 == 0 { half(top[k], top[k + 1]) }
        else { quarter(top[k], top[k + 1], top[k + 2]) }
    } else {
        let k = j - 2 * i;
        if k == 1 { quarter(top[1], top[0], left[1]) }
        else { quarter(left[k - 2], left[k - 1], left[k]) }
    }
}

fn vertical_left(edge: &[i32; 10], i: usize, j: usize) -> i32 {
    let k = 1 + i + j / 2;
    if j % 2 == 0 { half(edge[k], edge[k + 1]) }
    else { quarter(edge[k], edge[k + 1], edge[k + 2]) }
}

pub fn pred4(plane: &mut [u8], stride: usize, x: usize, y: usize, mode: usize,
             top_right: bool, first: usize) -> Option<()> {
    if !fits(plane.len(), stride, x, y, 4) || mode > 8 { return None; }
    let (has_left, has_top, corner) = luma_edges(stride, x, y, mode, first)?;

    let start = y * stride + x;
    let mut top = [128i32; 10];
    let mut left = [128i32; 10];
    if corner {
        top[0] = plane[start - stride - 1] as i32;
        left[0] = top[0];
    }
    let mut total = 0;
    for i in 0..4 {
        if has_top {
            top[i + 1] = plane[start - stride + i] as i32;
            total += top[i + 1];
        }
        if has_left {
            left[i + 1] = plane[start + i * stride - 1] as i32;
            total += left[i + 1];
        }
    }
    let dc = if has_left && has_top { (total + 4) >> 3 }
             else if has_left || has_top { (total + 2) >> 2 } else { 128 };
    // Top-right is never earlier in raster order than top; the caller also
    // excludes blocks that have not been decoded yet within this picture.
    for i in 4..9 {
        top[i + 1] = if i < 8 && has_top && top_right && stride - x >= 8 {
            plane[start - stride + i] as i32
        } else { top[i] };
        left[i + 1] = left[4];
    }
    for j in 0..4 {
        for i in 0..4 {
            let value = match mode {
                0 => top[i + 1],
                1 => left[j + 1],
                2 => dc,
                3 => quarter(top[1 + i + j], top[2 + i + j], top[3 + i + j]),
                4 => {
                    if i == j { quarter(left[1], top[0], top[1]) }
                    else if i > j { quarter(top[i-j-1], top[i-j], top[i-j+1]) }
                    else { quarter(left[j-i-1], left[j-i], left[j-i+1]) }
                }
                5 => vertical_right(&top, &left, i, j),
                6 => vertical_right(&left, &top, j, i),
                7 => vertical_left(&top, i, j),
                _ => vertical_left(&left, j, i),
            };
            plane[start + j * stride + i] = value as u8;
        }
    }
    Some(())
}

fn slope(edge: &[i32; 17], n: usize) -> i32 {
    let half = n / 2;
    let mut gradient = 0;
    for k in 1..half + 1 {
        gradient += k as i32 * (edge[half + k] - edge[half - k]);
    }
    if n == 16 { (5 * gradient + 32) >> 6 } else { (17 * gradient + 16) >> 5 }
}

// Internal modes: 0 vertical, 1 horizontal, 2 DC, 3 plane.
fn predict(plane: &mut [u8], stride: usize, x: usize, y: usize, n: usize, mode: usize,
           first: usize) -> Option<()> {
    if !fits(plane.len(), stride, x, y, n) || mode > 3 { return None; }
    let (has_left, has_top, corner) = edges(stride, x, y, n, first);
    if (!has_top && mode == 0) || (!has_left && mode == 1) || (!corner && mode == 3) {
        return None;
    }
    let start = y * stride + x;
    let mut top = [0i32; 17];
    let mut left = [0i32; 17];
    let mut t = [0i32; 2];
    let mut l = [0i32; 2];
    for i in 0..n {
        // A single accumulator for luma, one per four-pixel side for chroma.
        let k = if n == 8 { i / 4 } else { 0 };
        if has_top {
            top[i + 1] = plane[start - stride + i] as i32;
            t[k] += top[i + 1];
        }
        if has_left {
            left[i + 1] = plane[start + i * stride - 1] as i32;
            l[k] += left[i + 1];
        }
    }
    let mut dc = [128i32; 4];
    let mut b = 0;
    let mut c = 0;
    if mode == 3 {
        top[0] = plane[start - stride - 1] as i32;
        left[0] = top[0];
        b = slope(&top, n);
        c = slope(&left, n);
    } else if mode == 2 {
        if n == 16 {
            if has_left && has_top { dc[0] = (t[0] + l[0] + 16) >> 5; }
            else if has_left || has_top { dc[0] = (t[0] + l[0] + 8) >> 4; }
        } else {
            for j in 0..2 {
                for i in 0..2 {
                    // With both sides present only diagonal quadrants average both.
                    if has_left && has_top && i == j { dc[j*2+i] = (t[i] + l[j] + 4) >> 3; }
                    else if has_top && (!has_left || i == 1) { dc[j*2+i] = (t[i] + 2) >> 2; }
                    else if has_left { dc[j*2+i] = (l[j] + 2) >> 2; }
                }
            }
        }
    }
    let a = 16 * (top[n] + left[n]);
    let center = (n / 2 - 1) as i32;
    for j in 0..n {
        for i in 0..n {
            let v = match mode {
                0 => top[i + 1],
                1 => left[j + 1],
                2 => if n == 16 { dc[0] } else { dc[(j / 4) * 2 + i / 4] },
                _ => ((a + b * (i as i32 - center) + c * (j as i32 - center) + 16) >> 5).max(0).min(255),
            };
            plane[start + j * stride + i] = v as u8;
        }
    }
    Some(())
}

pub fn pred16(plane: &mut [u8], stride: usize, x: usize, y: usize, mode: usize,
              first: usize) -> Option<()> {
    predict(plane, stride, x, y, 16, mode, first)
}

pub fn pred8(plane: &mut [u8], stride: usize, x: usize, y: usize, mode: usize,
             first: usize) -> Option<()> {
    let mapped = match mode { 0 => 2, 1 => 1, 2 => 0, 3 => 3, _ => return None };
    predict(plane, stride, x, y, 8, mapped, first)
}

// Scale factors for even/even, mixed parity and odd/odd frequency positions.
const V: [[i64; 3]; 6] = [[10, 13, 16], [11, 14, 18], [13, 16, 20],
                         [14, 18, 23], [16, 20, 25], [18, 23, 29]];

fn hadamard(a: i64, b: i64, c: i64, d: i64) -> [i64; 4] {
    [a + b + c + d, a + b - c - d, a - b - c + d, a - b + c - d]
}

fn checked_dc(v: i64) -> Option<i32> {
    if v < i32::MIN as i64 || v > i32::MAX as i64 { None } else { Some(v as i32) }
}

pub fn luma_dc(coeff: &[i32; 16], qp: usize) -> Option<[i32; 16]> {
    if qp > 51 { return None; }
    let mut rows = [[0i64; 4]; 4];
    for j in 0..4 {
        let k = 4 * j;
        rows[j] = hadamard(coeff[k] as i64, coeff[k+1] as i64, coeff[k+2] as i64, coeff[k+3] as i64);
    }
    let factor = V[qp % 6][0] << (qp / 6);
    let mut dc = [0i32; 16];
    for i in 0..4 {
        let col = hadamard(rows[0][i], rows[1][i], rows[2][i], rows[3][i]);
        for j in 0..4 { dc[j*4+i] = checked_dc((col[j] * factor + 2) >> 2)?; }
    }
    Some(dc)
}

pub fn chroma_dc(coeff: &[i32; 16], qp: usize) -> Option<[i32; 4]> {
    if qp > 39 { return None; }
    let a = coeff[0] as i64;
    let b = coeff[1] as i64;
    let c = coeff[2] as i64;
    let d = coeff[3] as i64;
    let block = [a + b + c + d, a - b + c - d, a + b - c - d, a - b - c + d];
    let factor = V[qp % 6][0] << (qp / 6);
    let mut dc = [0i32; 4];
    for i in 0..4 { dc[i] = checked_dc((block[i] * factor) >> 1)?; }
    Some(dc)
}

fn inverse(a: i64, b: i64, c: i64, d: i64) -> [i64; 4] {
    let even0 = a + c;
    let even1 = a - c;
    let odd0 = (b >> 1) - d;
    let odd1 = b + (d >> 1);
    [even0 + odd1, even1 + odd0, even1 - odd0, even0 - odd1]
}

// Shared 4x4 inverse quantization, transform and prediction addition. Some(dc)
// substitutes a pre-scaled Hadamard DC term for Intra16x16 and chroma blocks.
pub fn residual(plane: &mut [u8], stride: usize, x: usize, y: usize, qp: usize,
                coeff: &[i32; 16], dc: Option<i32>) -> Option<()> {
    if qp > 51 || !fits(plane.len(), stride, x, y, 4) { return None; }
    // Even an arbitrary i32 input, scaled by at most 29*256 then summed over
    // sixteen coefficients, fits i64. Use signed arithmetic shifts throughout.
    let mut rows = [[0i64; 4]; 4];
    for j in 0..4 {
        let mut v = [0i64; 4];
        for i in 0..4 {
            let factor = V[qp % 6][(i & 1) + (j & 1)] << (qp / 6);
            v[i] = coeff[j*4+i] as i64 * factor;
        }
        if j == 0 {
            if let Some(value) = dc { v[0] = value as i64; }
        }
        rows[j] = inverse(v[0], v[1], v[2], v[3]);
    }
    for i in 0..4 {
        let col = inverse(rows[0][i], rows[1][i], rows[2][i], rows[3][i]);
        for j in 0..4 {
            let k = (y + j) * stride + x + i;
            let value = plane[k] as i64 + ((col[j] + 32) >> 6);
            plane[k] = value.max(0).min(255) as u8;
        }
    }
    Some(())
}
