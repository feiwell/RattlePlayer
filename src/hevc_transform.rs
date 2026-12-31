// ITU-T H.265 §§8.6.1–4. Main / Main 10, 4:2:0, flat scaling lists.
// The integer basis entries are normative, not rounded runtime cosines.
const LEVEL: [i64; 6] = [40, 45, 51, 57, 64, 72];
const SINE: [[i32; 4]; 4] = [
    [29, 55, 74, 84], [74, 74, 0, -74],
    [84, -29, -74, 55], [55, -84, 74, -29],
];
// AC basis at phases k*pi/64, with odd symmetry around pi/2. Entries
// at k=0 and k=32 aren't used: DC is handled separately and always 64.
const COSINE: [i32; 64] = [
     0, 90, 90, 90, 89, 88, 87, 85, 83, 82, 80, 78, 75, 73, 70, 67,
    64, 61, 57, 54, 50, 46, 43, 38, 36, 31, 25, 22, 18, 13,  9,  4,
     0, -4, -9,-13,-18,-22,-25,-31,-36,-38,-43,-46,-50,-54,-57,-61,
   -64,-67,-70,-73,-75,-78,-80,-82,-83,-85,-87,-88,-89,-90,-90,-90,
];

pub use hevc_qp::chroma_qp;

// One inverse transform. Each input has already been clipped to i16, so
// even the largest sum (32 terms, magnitude <= 90*32768 each) fits i32.
fn inverse(v: &[i32; 32], n: usize, dst: bool) -> [i32; 32] {
    let mut out = [0i32; 32];
    if dst {
        for k in 0..4 {
            for x in 0..4 { out[x] += v[k]*SINE[k][x]; }
        }
        return out;
    }
    // Even frequencies form the half-size transform. At each doubling
    // add the odd frequencies with opposite signs at reflected positions.
    // Unroll the common 4- and 8-point butterflies. The same stages
    // form the even part of a 16- or 32-point transform.
    let q = n/4;
    let a = 64*(v[0]+v[2*q]);
    let b = 64*(v[0]-v[2*q]);
    let c = 83*v[q]+36*v[3*q];
    let d = 36*v[q]-83*v[3*q];
    out[0] = a+c;
    out[1] = b+d;
    out[2] = b-d;
    out[3] = a-c;
    if n == 4 { return out; }
    let r = n/8;
    let (e,f,g,h) = (v[r],v[3*r],v[5*r],v[7*r]);
    let odd8 = [89*e+75*f+50*g+18*h, 75*e-18*f-89*g-50*h,
                50*e-89*f+18*g+75*h, 18*e-50*f+75*g-89*h];
    for x in 0..4 {
        out[7-x] = out[x]-odd8[x];
        out[x] += odd8[x];
    }
    let mut span = 16;
    while span <= n {
        let mut odd = [0i32; 16];
        let mut k = 1;
        while k < span {
            let a = v[k*(n/span)];
            if a != 0 {
                let step = k*(32/span);
                for x in 0..span/2 {
                    let phase = step*(2*x+1);
                    let value = a*COSINE[phase & 63];
                    odd[x] += if phase & 64 == 0 { value } else { -value };
                }
            }
            k += 2;
        }
        for x in 0..span/2 {
            out[span-1-x] = out[x]-odd[x];
            out[x] += odd[x];
        }
        span *= 2;
    }
    out
}

fn clip(x: i32) -> i32 { x.max(-32768).min(32767) }

// x, y, stride and block size are in the destination plane's samples. The
// caller supplies the mapped plane QP and raster coefficients (pitch n).
pub fn add(pixels: &mut [u16], stride: usize, x: usize, y: usize, log2: usize,
           qp: usize, dst: bool, skip: bool, coeff: &[i32; 1024], dc: bool, depth: usize) -> Option<()> {
    if depth != 8 && depth != 10 { return None; }
    if log2 < 2 || log2 > 5 || qp > 51+6*(depth-8) || ((dst || skip) && log2 != 2) { return None; }
    let n = 1usize << log2;
    if stride < n || x > stride-n || pixels.len()/stride < n || y > pixels.len()/stride-n {
        return None;
    }
    // A flat scaling-list factor 16 cancels four bits from (8-301). The
    // signed 16-bit coefficient limits stay fixed at both bit depths.
    let scale = LEVEL[qp%6] << (qp/6);
    let shift = depth+log2-9;
    let bias = 1i64 << (shift-1);
    let max_sample = (1i32 << depth)-1;
    // For transform skip, combine the left shift of (8-298) with (8-299).
    let out_shift = if skip { 15-depth-log2 } else { 20-depth };
    let out_bias = 1i32 << (out_shift-1);
    if dc && !dst && !skip {
        // The DC basis is 64 at every sample. Preserve both roundings.
        let d = ((coeff[0] as i64*scale+bias) >> shift).max(-32768).min(32767) as i32;
        let vertical = clip((64*d+64) >> 7);
        let delta = (64*vertical+out_bias) >> out_shift;
        if delta != 0 {
            for j in y..y+n {
                for v in &mut pixels[j*stride+x..j*stride+x+n] {
                    *v = (*v as i32+delta).max(0).min(max_sample) as u16;
                }
            }
        }
        return Some(());
    }
    let mut tmp = [[0i32;32];32];
    for col in 0..n {
        let mut v = [0i32; 32];
        let mut nonzero = false;
        for row in 0..n {
            let level = coeff[row*n+col] as i64;
            if level == 0 { continue; }
            let d = (level*scale + bias) >> shift;
            v[row] = d.max(-32768).min(32767) as i32;
            nonzero = true;
        }
        if !nonzero { continue; }
        if skip {
            for row in 0..n {
                let p = (y+row)*stride+x+col;
                let sample = pixels[p] as i32 + ((v[row]+out_bias) >> out_shift);
                pixels[p] = sample.max(0).min(max_sample) as u16;
            }
        } else {
            // Vertical before horizontal: intermediate rounding is observable.
            let vertical = inverse(&v, n, dst);
            for row in 0..n { tmp[row][col] = clip((vertical[row]+64) >> 7); }
        }
    }
    if !skip {
        for row in 0..n {
            let horizontal = inverse(&tmp[row], n, dst);
            let base = (y+row)*stride+x;
            for col in 0..n {
                let sample = pixels[base+col] as i32 + ((horizontal[col]+out_bias) >> out_shift);
                pixels[base+col] = sample.max(0).min(max_sample) as u16;
            }
        }
    }
    Some(())
}
