// H.264 High, progressive 8-bit luma. Prediction uses already reconstructed,
// un-deblocked pixels. Coefficients are supplied after the 8x8 inverse scan.

fn fits(len: usize, stride: usize, x: usize, y: usize) -> bool {
    stride >= 8 && x <= stride - 8 && len / stride >= 8 && y <= len / stride - 8
}

fn half(a: i32, b: i32) -> i32 { (a + b + 1) >> 1 }

fn smooth(a: i32, b: i32, c: i32) -> i32 { (a + 2*b + c + 2) >> 2 }

// Edges start with the shared corner. Positions 1..8 are immediate neighbors;
// the top extends through position 16. Position 17 replicates the filtered end.
fn vertical_right(top: &[i32; 18], left: &[i32; 18], x: usize, y: usize) -> i32 {
    if 2*x >= y {
        let z = 2*x - y;
        let k = z/2;
        if z % 2 == 0 { half(top[k], top[k+1]) }
        else { smooth(top[k], top[k+1], top[k+2]) }
    } else {
        let k = y - 2*x;
        if k == 1 { smooth(top[1], top[0], left[1]) }
        else { smooth(left[k-2], left[k-1], left[k]) }
    }
}

fn vertical_left(edge: &[i32; 18], x: usize, y: usize) -> i32 {
    let k = 1 + x + y/2;
    if y % 2 == 0 { half(edge[k], edge[k+1]) }
    else { smooth(edge[k], edge[k+1], edge[k+2]) }
}

pub fn pred8(plane: &mut [u8], stride: usize, x: usize, y: usize,
             mode: usize, top_right: bool, first: usize) -> Option<()> {
    if !fits(plane.len(), stride, x, y) || mode > 8 { return None; }
    let (has_left, has_top, corner) = crate::intra::luma_edges(stride, x, y, mode, first)?;
    let start = y * stride + x;
    let mut a = [128i32; 18];
    let mut b = [128i32; 10];
    if has_top {
        for k in 1..17 {
            a[k] = if k <= 8 || (top_right && stride-x >= 16) {
                plane[start-stride+k-1] as i32
            } else { a[8] };
        }
        a[17] = a[16];
    }
    if has_left {
        for k in 1..9 { b[k] = plane[start + (k-1)*stride - 1] as i32; }
        b[9] = b[8];
    }
    // Filter from the original edges, not in-place. At a picture/slice boundary
    // the missing corner is replaced separately by each edge's first sample.
    let mut top = [128i32; 18];
    let mut left = [128i32; 18];
    if corner {
        a[0] = plane[start-stride-1] as i32;
        b[0] = a[0];
        top[0] = smooth(b[1], a[0], a[1]);
        left[0] = top[0];
    } else {
        a[0] = a[1];
        b[0] = b[1];
    }
    for k in 1..17 { top[k] = smooth(a[k-1], a[k], a[k+1]); }
    top[17] = top[16];
    let mut sum = 0;
    for k in 1..9 {
        left[k] = smooth(b[k-1], b[k], b[k+1]);
        if has_left { sum += left[k]; }
        if has_top { sum += top[k]; }
    }
    for k in 9..18 { left[k] = left[8]; }
    let dc = if has_left && has_top { (sum+8) >> 4 }
             else if has_left || has_top { (sum+4) >> 3 } else { 128 };
    for j in 0..8 {
        for i in 0..8 {
            let v = match mode {
                0 => top[i+1],
                1 => left[j+1],
                2 => dc,
                3 => smooth(top[i+j+1], top[i+j+2], top[i+j+3]),
                4 => {
                    if i == j { smooth(left[1], top[0], top[1]) }
                    else if i > j { smooth(top[i-j-1], top[i-j], top[i-j+1]) }
                    else { smooth(left[j-i-1], left[j-i], left[j-i+1]) }
                }
                5 => vertical_right(&top, &left, i, j),
                6 => vertical_right(&left, &top, j, i),
                7 => vertical_left(&top, i, j),
                _ => vertical_left(&left, j, i),
            };
            plane[start+j*stride+i] = v as u8;
        }
    }
    Some(())
}

// Normalization classes repeat in each 4x4 quadrant of the 8x8 matrix.
const CLASS: [[usize; 4]; 4] = [[0,3,4,3],[3,1,5,1],[4,5,2,5],[3,1,5,1]];
const V: [[i64; 6]; 6] = [
    [20,18,32,19,25,24], [22,19,35,21,28,26], [26,23,42,24,33,31],
    [28,25,45,26,35,33], [32,28,51,30,40,38], [36,32,58,34,46,43],
];

fn inverse(v: &[i64; 8]) -> [i64; 8] {
    let e0 = v[0] + v[4];
    let e2 = v[0] - v[4];
    let e4 = (v[2] >> 1) - v[6];
    let e6 = v[2] + (v[6] >> 1);
    let e1 = -v[3] + v[5] - v[7] - (v[7] >> 1);
    let e3 = v[1] + v[7] - v[3] - (v[3] >> 1);
    let e5 = -v[1] + v[7] + v[5] + (v[5] >> 1);
    let e7 = v[3] + v[5] + v[1] + (v[1] >> 1);
    let f0 = e0 + e6;
    let f2 = e2 + e4;
    let f4 = e2 - e4;
    let f6 = e0 - e6;
    let f1 = e1 + (e7 >> 2);
    let f3 = e3 + (e5 >> 2);
    let f5 = (e3 >> 2) - e5;
    let f7 = e7 - (e1 >> 2);
    [f0+f7, f2+f5, f4+f3, f6+f1, f6-f1, f4-f3, f2-f5, f0-f7]
}

pub fn residual(plane: &mut [u8], stride: usize, x: usize, y: usize, qp: usize,
                coeff: &[i32; 64]) -> Option<()> {
    if qp > 51 || !fits(plane.len(), stride, x, y) { return None; }
    let mut rows = [[0i64; 8]; 8];
    // Flat list (16) divided by 64. i64 also covers arbitrary i32 coefficients:
    // dequantized magnitude < 2^43, each butterfly pass grows by less than 16.
    for j in 0..8 {
        let mut v = [0i64; 8];
        for i in 0..8 {
            let scale = V[qp%6][CLASS[j%4][i%4]] << (qp/6);
            v[i] = (coeff[j*8+i] as i64 * scale + 2) >> 2;
        }
        rows[j] = inverse(&v);
    }
    for i in 0..8 {
        let mut v = [0i64; 8];
        for j in 0..8 { v[j] = rows[j][i]; }
        let col = inverse(&v);
        for j in 0..8 {
            let k = (y+j)*stride+x+i;
            let value = plane[k] as i64 + ((col[j]+32) >> 6);
            plane[k] = value.max(0).min(255) as u8;
        }
    }
    Some(())
}
