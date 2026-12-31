// H.264 §8.7: progressive 8-bit 4:2:0, in macroblock raster order.
use crate::inter::Motion;
#[cfg(feature = "simd")]
use std::simd::prelude::*;

// NoLuma variants describe the minimum prediction partition size when
// no luma coefficients were coded. Inside a partition both lists match.
pub enum Edges { All, Transform8, NoLuma8, NoLuma16 }

pub struct SliceFilter {
    pub first: usize,
    pub end: usize,
    pub mode: usize,
    pub alpha: i32,
    pub beta: i32,
}

// Tables 8-16 and 8-17, indexed from 16; below 16 alpha or beta is zero.
const ALPHA: [i32; 36] = [
    4,4,5,6,7,8,9,10,12,13,15,17,20,22,25,28,32,36,
    40,45,50,56,63,71,80,90,101,113,127,144,162,182,203,226,255,255,
];
const BETA: [i32; 36] = [
    2,2,2,3,3,3,3,4,4,4,6,6,7,7,8,8,9,9,
    10,10,11,11,12,12,13,13,14,14,15,15,16,16,17,17,18,18,
];
const TC: [[i32; 3]; 36] = [
    [0,0,0],[0,0,1],[0,0,1],[0,0,1],[0,0,1],[0,1,1],
    [0,1,1],[1,1,1],[1,1,1],[1,1,1],[1,1,1],[1,1,2],
    [1,1,2],[1,1,2],[1,1,2],[1,2,3],[1,2,3],[2,2,3],
    [2,2,4],[2,3,4],[2,3,4],[3,3,5],[3,4,6],[3,4,6],
    [4,5,7],[4,5,8],[4,6,9],[5,7,10],[6,8,11],[6,8,13],
    [7,10,14],[8,11,16],[9,12,18],[10,13,20],[11,15,23],[13,17,25],
];

// Interleave opposite rows three times to transpose the eight taps on
// vertical boundaries. The same operation converts the result back.
#[cfg(feature = "simd")]
#[inline(always)]
fn transpose(mut x: [u8x8; 8]) -> [u8x8; 8] {
    for _ in 0..3 {
        let (a,b) = x[0].interleave(x[4]);
        let (c,d) = x[1].interleave(x[5]);
        let (e,f) = x[2].interleave(x[6]);
        let (g,h) = x[3].interleave(x[7]);
        x = [a,b,c,d,e,f,g,h];
    }
    x
}

// For both directions each eligible edge has four samples on either side.
// Internal boundaries fall on multiples of four, including even edges of
// chroma. At MB boundaries filter() already excluded missing neighbors.
// Snapshot both sides before writing. The largest weighted sum is 2044.
#[cfg(feature = "simd")]
#[inline(always)]
fn filter8(buf: &mut [u8], q: usize, stride: usize, vertical: bool, uv: bool,
           a: i32, b: i32, strong: bool, tc: i16x8) {
    let start = q - if vertical { 4 } else { 4*stride };
    let mut taps = [u8x8::splat(0); 8];
    for i in 0..8 {
        taps[i] = u8x8::from_slice(&buf[start+i*stride..]);
    }
    if vertical { taps = transpose(taps); }
    let p1 = taps[2].cast::<i16>();
    let p0 = taps[3].cast::<i16>();
    let q0 = taps[4].cast::<i16>();
    let q1 = taps[5].cast::<i16>();
    let zero = i16x8::splat(0);
    let one = i16x8::splat(1);
    let three = i16x8::splat(3);
    let four = i16x8::splat(4);
    let b = i16x8::splat(b as i16);
    let active = tc.simd_ge(zero) & (p0-q0).abs().simd_lt(i16x8::splat(a as i16))
        & (p1-p0).abs().simd_lt(b) & (q1-q0).abs().simd_lt(b);
    if !active.any() { return; }
    if strong {
        let two = i16x8::splat(2);
        let pair = p0+q0;
        let mut dp = (p1*two+p0+q1+two) >> two;
        let mut dq = (q1*two+q0+p1+two) >> two;
        if !uv {
            let p2 = taps[1].cast::<i16>();
            let q2 = taps[6].cast::<i16>();
            let p3 = taps[0].cast::<i16>();
            let q3 = taps[7].cast::<i16>();
            let smooth = active & (p0-q0).abs().simd_lt(i16x8::splat(((a>>2)+2) as i16));
            let ap = smooth & (p2-p0).abs().simd_lt(b);
            let aq = smooth & (q2-q0).abs().simd_lt(b);
            let shared = pair*two+p1+q1+four;
            dp = ap.select((shared+p2+p1) >> three, dp);
            dq = aq.select((shared+q2+q1) >> three, dq);
            taps[2] = ap.select((p2+p1+pair+two) >> two,p1).cast::<u8>();
            taps[5] = aq.select((q2+q1+pair+two) >> two,q1).cast::<u8>();
            taps[1] = ap.select((p3*two+p2*three+p1+pair+four) >> three,p2).cast::<u8>();
            taps[6] = aq.select((q3*two+q2*three+q1+pair+four) >> three,q2).cast::<u8>();
        }
        taps[3] = active.select(dp,p0).cast::<u8>();
        taps[4] = active.select(dq,q0).cast::<u8>();
    } else {
        let mut limit = tc+one;
        if !uv {
            let p2 = taps[1].cast::<i16>();
            let q2 = taps[6].cast::<i16>();
            let ap = (p2-p0).abs().simd_lt(b);
            let aq = (q2-q0).abs().simd_lt(b);
            // True lanes are -1. A disabled segment has tc = -1 and
            // must leave p1/q1 unchanged as well as p0/q0.
            limit = tc-ap.to_simd()-aq.to_simd();
            let avg = (p0+q0+one) >> one;
            let dp = (((p2+avg) >> one)-p1).simd_max(-tc).simd_min(tc);
            let dq = (((q2+avg) >> one)-q1).simd_max(-tc).simd_min(tc);
            taps[2] = (p1+(dp & (ap & active).to_simd())).cast::<u8>();
            taps[5] = (q1+(dq & (aq & active).to_simd())).cast::<u8>();
        }
        limit &= active.to_simd();
        let delta = (((q0-p0)*four+p1-q1+four) >> three)
            .simd_max(-limit).simd_min(limit);
        let max = i16x8::splat(255);
        taps[3] = (p0+delta).simd_max(zero).simd_min(max).cast::<u8>();
        taps[4] = (q0-delta).simd_max(zero).simd_min(max).cast::<u8>();
    }
    if vertical { taps = transpose(taps); }
    for i in 0..8 {
        taps[i].copy_to_slice(&mut buf[start+i*stride..]);
    }
}

// q is the first pixel on the current side of the boundary. Read all taps
// before writing: the two halves use each other's original, not filtered, data.
fn line(buf: &mut [u8], q: usize, d: usize, a: i32, b: i32, tc: i32, strong: bool, uv: bool) {
    let p0 = buf[q-d] as i32;
    let q0 = buf[q] as i32;
    if (p0-q0).abs() >= a { return; }
    let p1 = buf[q-2*d] as i32;
    let q1 = buf[q+d] as i32;
    if (p1-p0).abs() >= b || (q1-q0).abs() >= b { return; }
    let p2 = buf[q-3*d] as i32;
    let q2 = buf[q+2*d] as i32;
    let ap = !uv && (p2-p0).abs() < b;
    let aq = !uv && (q2-q0).abs() < b;
    if strong {
        let smooth = (p0-q0).abs() < (a >> 2) + 2;
        if ap && smooth {
            let p3 = buf[q-4*d] as i32;
            buf[q-d] = ((p2 + 2*p1 + 2*p0 + 2*q0 + q1 + 4) >> 3) as u8;
            buf[q-2*d] = ((p2 + p1 + p0 + q0 + 2) >> 2) as u8;
            buf[q-3*d] = ((2*p3 + 3*p2 + p1 + p0 + q0 + 4) >> 3) as u8;
        } else {
            buf[q-d] = ((2*p1 + p0 + q1 + 2) >> 2) as u8;
        }
        if aq && smooth {
            let q3 = buf[q+3*d] as i32;
            buf[q] = ((q2 + 2*q1 + 2*q0 + 2*p0 + p1 + 4) >> 3) as u8;
            buf[q+d] = ((q2 + q1 + q0 + p0 + 2) >> 2) as u8;
            buf[q+2*d] = ((2*q3 + 3*q2 + q1 + q0 + p0 + 4) >> 3) as u8;
        } else {
            buf[q] = ((2*q1 + q0 + p1 + 2) >> 2) as u8;
        }
    } else {
        let limit = tc + uv as i32 + ap as i32 + aq as i32;
        let delta = ((4*(q0-p0) + p1-q1 + 4) >> 3).max(-limit).min(limit);
        buf[q-d] = (p0 + delta).max(0).min(255) as u8;
        buf[q] = (q0 - delta).max(0).min(255) as u8;
        let avg = (p0 + q0 + 1) >> 1;
        if ap {
            let adj = ((p2 + avg - 2*p1) >> 1).max(-tc).min(tc);
            buf[q-2*d] = (p1 + adj) as u8;
        }
        if aq {
            let adj = ((q2 + avg - 2*q1) >> 1).max(-tc).min(tc);
            buf[q+d] = (q1 + adj) as u8;
        }
    }
}

fn edge(buf: &mut [u8], start: usize, stride: usize, vertical: bool, uv: bool,
        qp: usize, alpha: i32, beta: i32, bs: &[usize; 4]) {
    let ia = (qp as i32 + alpha).min(51);
    let ib = (qp as i32 + beta).min(51);
    if ia < 16 || ib < 16 { return; }
    let index = (ia-16) as usize;
    let a = ALPHA[index];
    let b = BETA[(ib-16) as usize];
    let (across, along) = if vertical { (1, stride) } else { (stride, 1) };
    // The strong macroblock boundary always has bS=4 on all four segments.
    #[cfg(feature = "simd")]
    if (bs[0] | bs[1] | bs[2] | bs[3]) < 4 || bs == &[4;4] {
        let strong = bs[0] == 4;
        let threshold = |s: usize| {
            if s == 0 { -1i16 } else if strong { 0 } else { TC[index][s-1] as i16 }
        };
        let t = threshold(bs[0]);
        let u = threshold(bs[1]);
        let v = threshold(bs[2]);
        let w = threshold(bs[3]);
        if uv {
            filter8(buf,start,stride,vertical,true,a,b,strong,i16x8::from_array([t,t,u,u,v,v,w,w]));
        } else {
            filter8(buf,start,stride,vertical,false,a,b,strong,i16x8::from_array([t,t,t,t,u,u,u,u]));
            filter8(buf,start+8*along,stride,vertical,false,a,b,strong,i16x8::from_array([v,v,v,v,w,w,w,w]));
        }
        return;
    }
    let span = if uv { 2 } else { 4 };
    for i in 0..4 {
        let strength = bs[i];
        if strength == 0 { continue; }
        let tc = if strength == 4 { 0 } else { TC[index][strength-1] };
        for k in 0..span {
            line(buf, start + (i*span+k)*along, across, a, b, tc, strength == 4, uv);
        }
    }
}

// Each prediction is (DPB picture id, quarter-sample dx, dy). Reference
// indices alone cannot identify the same picture across the two lists.
fn close(a: (i32,i32,i32), b: (i32,i32,i32)) -> bool {
    a.0 == b.0 && (a.0 == -1 || ((a.1 as i64 - b.1 as i64).abs() < 4
                             && (a.2 as i64 - b.2 as i64).abs() < 4))
}

// With no residuals bS is zero iff both predictions match in at least one
// pairing. When a B block uses the very same picture twice, both pairings
// are possible and either can meet the motion threshold.
fn same_motion(motion: &Motion, p: usize, q: usize) -> bool {
    let p0 = motion.edge_motion(p, 0);
    let p1 = motion.edge_motion(p, 1);
    let q0 = motion.edge_motion(q, 0);
    let q1 = motion.edge_motion(q, 1);
    (close(p0, q0) && close(p1, q1)) || (close(p0, q1) && close(p1, q0))
}

// Classification uses only motion, transform and quantization metadata.
// A slice worker may compute this list before any pixel is filtered.
pub struct Boundary {
    luma: u32,
    chroma: u32,
    qp: u8,
    qpc: u8,
    vertical: bool,
    strengths: [u8;4],
}

// A worker's offsets are local to its band. A whole-row boundary at
// slice.first advances luma by 256 samples per MB and chroma by 64.
pub fn apply_boundaries(pixels: &mut [u8], cols: usize, rows: usize,
                        slice: &SliceFilter, edges: &[Boundary]) {
    let area = cols*rows*256;
    let stride = cols*16;
    for op in edges {
        let s = op.strengths;
        let bs = [s[0] as usize,s[1] as usize,s[2] as usize,s[3] as usize];
        edge(pixels,slice.first*256+op.luma as usize,stride,op.vertical,false,op.qp as usize,
             slice.alpha,slice.beta,&bs);
        if op.qpc != 0 {
            let start = area+slice.first*64+op.chroma as usize;
            for plane in 0..2 {
                edge(pixels,start + plane*(area/4),stride/2,op.vertical,true,op.qpc as usize,
                     slice.alpha,slice.beta,&bs);
            }
        }
    }
}

pub fn filter(pixels: &mut [u8], cols: usize, rows: usize, qps: &[(usize,usize)],
              intra: &[bool], counts: &[u8], motion: &Motion, edges: &[Edges],
              slice: &SliceFilter, mut plan: Option<&mut Vec<Boundary>>) -> Option<()> {
    let (alpha, beta) = (slice.alpha, slice.beta);
    if cols == 0 || cols > 256 || rows == 0 || rows > 135
        || alpha < -12 || alpha > 12 || beta < -12 || beta > 12 { return None; }
    let total = cols*rows;
    if slice.first >= slice.end || slice.end > total || slice.mode > 2 { return None; }
    if slice.mode == 1 { return Some(()); }
    // The first worker owns the final surface, but its metadata vectors
    // cover only its own slice until the other workers finish.
    let needed = if plan.is_some() { slice.end } else { total };
    if pixels.len() < total*384 || qps.len() < needed || intra.len() < needed
        || counts.len() < total*16 || motion.cells() != total*16 || edges.len() < needed {
        return None;
    }
    // Both table indices must reach 16 for a plane to change.
    let min_qp = (16 - alpha.min(beta)) as usize;
    let stride = cols*16;
    let area = total*256;
    // Filter in raster MB order: vertical edges first, then horizontal. For
    // 4:2:0 each even luma edge supplies four strengths for the chroma edge.
    for mb in slice.first..slice.end {
        if qps[mb].0 > 51 || qps[mb].1 > 51 { return None; }
        let x = mb % cols;
        let y = mb / cols;
        let top = y*16*stride + x*16;
        let grid = y*4*cols*4 + x*4;
        let step = match edges[mb] {
            Edges::All => 1,
            Edges::Transform8 | Edges::NoLuma8 => 2,
            Edges::NoLuma16 => 4,
        };
        for dir in 0..2 {
            let vertical = dir == 0;
            let (cross, along) = if vertical { (1, cols*4) } else { (cols*4, 1) };
            for i_edge in 0..4/step {
                let e = i_edge * step;
                let mut other = mb;
                if e == 0 {
                    if vertical && x == 0 || !vertical && y == 0 { continue; }
                    other -= if vertical { 1 } else { cols };
                    // Mode 2 disables only slice boundaries. In mode 0 the
                    // q-side slice supplies both offsets, even across slices.
                    if slice.mode == 2 && other < slice.first { continue; }
                }
                let qp = (qps[mb].0 + qps[other].0 + 1) / 2;
                let qpc = if e % 2 == 0 { (qps[mb].1 + qps[other].1 + 1) / 2 } else { 0 };
                if qp < min_qp && qpc < min_qp { continue; }
                let mut bs = [0usize; 4];
                if intra[mb] || intra[other] {
                    bs = if e == 0 { [4;4] } else { [3;4] };
                } else if matches!(edges[mb], Edges::NoLuma16 | Edges::NoLuma8)
                       && matches!(edges[other], Edges::NoLuma16 | Edges::NoLuma8) {
                    // Both sides have zero luma coefficients and one
                    // motion pair per prediction partition. Each spans
                    // two 4x4 segments, or all four in the 16x16 case.
                    let q = grid + e*cross;
                    let a = !same_motion(motion,q-cross,q);
                    let b = if step == 4 && matches!(edges[other], Edges::NoLuma16) { a }
                            else { !same_motion(motion,q+2*along-cross,q+2*along) };
                    if !a && !b { continue; }
                    bs = [a as usize, a as usize, b as usize, b as usize];
                } else {
                    for i in 0..4 {
                        let q = grid + e*cross + i*along;
                        let p = q - cross;
                        if counts[p] != 0 || counts[q] != 0 {
                            bs[i] = 2;
                        } else if !same_motion(motion, p, q) {
                            bs[i] = 1;
                        }
                    }
                    if bs[0] | bs[1] | bs[2] | bs[3] == 0 { continue; }
                }
                let offset = if vertical { e*4 } else { e*4*stride };
                let chroma = y*8*(stride/2) + x*8 + if vertical { e*2 } else { e*stride };
                if let Some(ops) = &mut plan {
                    ops.push(Boundary { luma: (top+offset) as u32, chroma: chroma as u32, qp: qp as u8,
                        qpc: if qpc >= min_qp { qpc as u8 } else { 0 }, vertical,
                        strengths: [bs[0] as u8,bs[1] as u8,bs[2] as u8,bs[3] as u8] });
                    continue;
                }
                edge(pixels, top+offset, stride, vertical, false, qp, alpha, beta, &bs);
                if qpc >= min_qp {
                    for plane in 0..2 {
                        edge(pixels, area + plane*(area/4) + chroma, stride/2, vertical,
                             true, qpc, alpha, beta, &bs);
                    }
                }
            }
        }
    }
    Some(())
}
