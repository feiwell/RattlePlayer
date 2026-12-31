// H.265 (09/2023) §§8.5.3.3.3–4. Predictions have 14-depth fractional
// bits (Q6 for Main, Q4 for Main 10). Only the final weighted result clips.
use crate::hevc_dpb::{Dpb, Refs};
use crate::hevc_params::Header;
#[cfg(feature = "simd")]
use std::simd::prelude::*;

type Rect = (usize,usize,usize,usize);
type Prediction = (i32,i32,i32); // list index (-1 if unused), quarter-luma dx, dy

const LUMA: [[i32;8];4] = [
    [0,0,0,64,0,0,0,0], [-1,4,-10,58,17,-5,1,0],
    [-1,4,-11,40,40,-11,4,-1], [0,1,-5,17,58,-10,4,-1],
];
const CHROMA: [[i32;8];8] = [
    [0,64,0,0,0,0,0,0], [-2,58,10,-2,0,0,0,0], [-4,54,16,-2,0,0,0,0], [-6,46,28,-4,0,0,0,0],
    [-4,36,36,-4,0,0,0,0], [-4,28,46,-6,0,0,0,0], [-2,16,54,-4,0,0,0,0], [-2,10,58,-2,0,0,0,0],
];

// Interpolate eight adjacent samples at once. Keep 32-bit accumulators
// through both passes, including the negative filter lobes. Call sites
// specialize the tap count for luma and chroma.
#[inline(always)]
fn horizontal(s: &[u16], dst: &mut [i32], f: &[i32;8], taps: usize, cut: usize) {
    let mut i = 0;
    #[cfg(feature = "simd")]
    while i+8 <= dst.len() {
        let mut sum = i32x8::splat(0);
        for k in 0..taps {
            sum += u16x8::from_slice(&s[i+k..]).cast::<i32>()*i32x8::splat(f[k]);
        }
        (sum >> i32x8::splat(cut as i32)).copy_to_slice(&mut dst[i..]);
        i += 8;
    }
    while i < dst.len() {
        let mut sum = 0;
        for k in 0..taps { sum += f[k]*(s[i+k] as i32); }
        dst[i] = sum >> cut;
        i += 1;
    }
}

#[inline(always)]
fn vertical(ring: &[[i32;64];8], y: usize, dst: &mut [i32], f: &[i32;8], taps: usize) {
    let mut i = 0;
    #[cfg(feature = "simd")]
    while i+8 <= dst.len() {
        let mut sum = i32x8::splat(0);
        for k in 0..taps {
            sum += i32x8::from_slice(&ring[(y+k)&7][i..])*i32x8::splat(f[k]);
        }
        (sum >> i32x8::splat(6)).copy_to_slice(&mut dst[i..]);
        i += 8;
    }
    while i < dst.len() {
        let mut sum = 0;
        for k in 0..taps { sum += f[k]*ring[(y+k)&7][i]; }
        dst[i] = sum >> 6;
        i += 1;
    }
}

// One sliding filter per reference. Keep at most eight horizontal rows
// instead of allocating two expanded prediction blocks for every small PU.
struct Sampler {
    col: [usize;71],
    contiguous: bool,
    top: i32,
    horizontal: [i32;8],
    vertical: [i32;8],
    nx: usize,
    ny: usize,
    ring: [[i32;64];8],
}

impl Sampler {
    fn new(stride: usize, pu: Rect, mv: Prediction, chroma: bool) -> Sampler {
        let shift = if chroma { 3 } else { 2 };
        let fx = (mv.1 & ((1 << shift)-1)) as usize;
        let fy = (mv.2 & ((1 << shift)-1)) as usize;
        let taps = if chroma { 4 } else { 8 };
        let nx = if fx == 0 { 1 } else { taps };
        let ny = if fy == 0 { 1 } else { taps };
        let left = pu.0 as i32 + (mv.1 >> shift) - (nx-1)/2;
        let top = pu.1 as i32 + (mv.2 >> shift) - (ny-1)/2;
        let mut col = [0usize;71];
        let span = pu.2+nx as usize-1;
        let contiguous = left >= 0 && left as usize+span <= stride;
        if contiguous {
            col[0] = left as usize;
        } else {
            for i in 0..span {
                col[i] = (left+i as i32).max(0).min(stride as i32-1) as usize;
            }
        }
        let horizontal = if chroma { CHROMA[fx] } else { LUMA[fx] };
        let vertical = if chroma { CHROMA[fy] } else { LUMA[fy] };
        Sampler { col, contiguous, top, horizontal, vertical, nx: nx as usize, ny: ny as usize, ring: [[0;64];8] }
    }

    fn row(&mut self, src: &[u16], stride: usize, width: usize, y: usize, cut: usize,
           dst: &mut [i32;64]) {
        // First row primes the ring. Each successive row adds one scanline.
        let start = if y == 0 { 0 } else { y+self.ny-1 };
        for j in start..y+self.ny {
            let row = (self.top+j as i32).max(0).min((src.len()/stride) as i32-1) as usize;
            let base = row*stride;
            let line = &mut self.ring[j&7];
            // Interior rows have consecutive samples. Fixed tap counts let
            // the compiler vectorize across pixels without a column gather.
            if self.contiguous {
                let start = base+self.col[0];
                let f = self.horizontal;
                let line = &mut line[..width];
                if self.nx == 1 {
                    let s = &src[start..start+width];
                    for i in 0..width { line[i] = (s[i] as i32) << (6-cut); }
                } else if self.nx == 4 {
                    horizontal(&src[start..start+width+3],line,&f,4,cut);
                } else {
                    horizontal(&src[start..start+width+7],line,&f,8,cut);
                }
            } else if self.nx == 1 {
                for i in 0..width { line[i] = (src[base+self.col[i]] as i32) << (6-cut); }
            } else {
                for i in 0..width {
                    let mut sum = 0;
                    for k in 0..self.nx { sum += self.horizontal[k]*(src[base+self.col[i+k]] as i32); }
                    // Truncate *before* vertical interpolation, without rounding
                    // or clipping negative filter lobes. The second pass is >>6.
                    line[i] = sum >> cut;
                }
            }
        }
        if self.ny == 1 {
            dst[..width].copy_from_slice(&self.ring[y&7][..width]);
        } else if self.ny == 4 {
            vertical(&self.ring,y,&mut dst[..width],&self.vertical,4);
        } else {
            vertical(&self.ring,y,&mut dst[..width],&self.vertical,8);
        }
    }
}

// Entire integer block is in bounds, so each source row is contiguous.
fn integer_start(src: &[u16], stride: usize, pu: Rect, mv: Prediction, chroma: bool) -> Option<usize> {
    let shift = if chroma { 3 } else { 2 };
    if (mv.1 | mv.2) & ((1<<shift)-1) != 0 { return None; }
    let (x,y,w,h) = pu;
    let sx = x as i32 + (mv.1 >> shift);
    let sy = y as i32 + (mv.2 >> shift);
    if sx < 0 || sy < 0 || sx as usize+w > stride || sy as usize+h > src.len()/stride { return None; }
    Some(sy as usize*stride + sx as usize)
}

fn plane(out: &mut [u16], src0: &[u16], src1: &[u16], stride: usize, pu: Rect,
         mv: [Prediction;2], weights: [(i32,i32);2], denom: usize, chroma: bool, depth: usize,
         origin: usize) {
    let (x,ref_y,w,h) = pu;
    let y = ref_y-origin;
    let (w0,o0) = weights[0];
    let (w1,o1) = weights[1];
    let bi = mv[1].0 >= 0;
    if w0 == 1<<denom && o0 == 0 && (!bi || (w1 == w0 && o1 == 0)) {
        if let Some(a) = integer_start(src0,stride,pu,mv[0],chroma) {
            if !bi {
                for j in 0..h {
                    let s = a+j*stride;
                    let d = (y+j)*stride+x;
                    out[d..d+w].copy_from_slice(&src0[s..s+w]);
                }
                return;
            }
            if let Some(b) = integer_start(src1,stride,pu,mv[1],chroma) {
                // Unity weights cancel the fractional bits. Round the mean up.
                for j in 0..h {
                    let d = (y+j)*stride+x;
                    let u = &src0[a+j*stride..a+j*stride+w];
                    let v = &src1[b+j*stride..b+j*stride+w];
                    let dst = &mut out[d..d+w];
                    let mut i = 0;
                    #[cfg(feature = "simd")]
                    while i+8 <= w {
                        let sum = u16x8::from_slice(&u[i..])+u16x8::from_slice(&v[i..]);
                        ((sum+u16x8::splat(1)) >> u16x8::splat(1)).copy_to_slice(&mut dst[i..]);
                        i += 8;
                    }
                    while i < w {
                        dst[i] = ((u[i] as u32+v[i] as u32+1)>>1) as u16;
                        i += 1;
                    }
                }
                return;
            }
        }
    }
    let cut = depth-8;
    let limit = (1i32<<depth)-1;
    let shift = denom+14-depth;
    // The slice header carries signed offsets in 8-bit units. Scale each
    // offset before combining them; the rounding bit is not scaled.
    let o0 = o0 << cut;
    let o1 = o1 << cut;
    let bias = if bi { (o0+o1+1)*(1<<shift) } else { (2*o0+1)*(1<<(shift-1)) };
    let mut a = Sampler::new(stride,pu,mv[0],chroma);
    let mut b = if bi { Some(Sampler::new(stride,pu,mv[1],chroma)) } else { None };
    let mut u = [0i32;64];
    let mut v = [0i32;64];
    for j in 0..h {
        let d = (y+j)*stride+x;
        a.row(src0,stride,w,j,cut,&mut u);
        if let Some(second) = &mut b { second.row(src1,stride,w,j,cut,&mut v); }
        let bits = shift + bi as usize;
        let dst = &mut out[d..d+w];
        let mut i = 0;
        #[cfg(feature = "simd")]
        while i+8 <= w {
            let mut value = i32x8::splat(w0)*i32x8::from_slice(&u[i..])+i32x8::splat(bias);
            if bi { value += i32x8::splat(w1)*i32x8::from_slice(&v[i..]); }
            let scaled = value >> i32x8::splat(bits as i32);
            let clamped = scaled.simd_max(i32x8::splat(0)).simd_min(i32x8::splat(limit));
            clamped.cast::<u16>().copy_to_slice(&mut dst[i..]);
            i += 8;
        }
        while i < w {
            let mut value = w0*u[i]+bias;
            if bi { value += w1*v[i]; }
            dst[i] = (value >> bits).max(0).min(limit) as u16;
            i += 1;
        }
    }
}

pub fn compensate(out: &mut [u16], width: usize, height: usize, pu: Rect, pair: [Prediction;2],
                  h: &Header, dpb: &Dpb, refs: &Refs, depth: usize, origin: usize) -> Option<()> {
    if depth != 8 && depth != 10 { return None; }
    let (x,y,w,rows) = pu;
    if width > 4096 || height > 2176 || (width | height | x | y | w | rows) & 3 != 0
        || w == 0 || rows == 0 || w > 64 || rows > 64 || x > width || y > height
        || w > width-x || rows > height-y || (pair[0].0 < 0 && pair[1].0 < 0) { return None; }
    let area = width*height;
    if origin > height || origin%4 != 0 || out.len() > area+area/2 || out.len()%3 != 0 { return None; }
    let out_area = out.len()/3*2;
    if out_area%width != 0 || out_area/width > height-origin || y+rows > out_area/width { return None; }
    let mut slot = [0usize;2];
    let mut weight = [[(1i32,0i32);3];2];
    let mut denom = [0usize;3];
    if h.weighted {
        denom = h.denom;
        for d in denom { if d > 7 { return None; } }
    }
    for l in 0..2 {
        let (index,dx,dy) = pair[l];
        if index == -1 { continue; }
        if index < 0 || index as usize >= refs.lists[l].len()
            || dx < -32768 || dx > 32767 || dy < -32768 || dy > 32767 { return None; }
        let r = index as usize;
        slot[l] = refs.lists[l][r];
        if slot[l] >= dpb.refs.len() || dpb.refs[slot[l]].pixels.len() != area+area/2 { return None; }
        if h.weighted {
            if r >= h.weights[l].len() { return None; }
            weight[l] = h.weights[l][r];
            for (gain,offset) in weight[l] {
                if gain < -128 || gain > 255 || offset < -128 || offset > 127 { return None; }
            }
        }
    }
    // Normalize L1-only to a single first predictor *after* list lookup.
    let a = (pair[0].0 < 0) as usize;
    let b = 1-a;
    let mut base = 0;
    let mut dst = 0;
    for p in 0..3 {
        let div = if p == 0 { 1 } else { 2 };
        let end = base+area/(div*div);
        let dst_end = dst+out_area/(div*div);
        let region = (x/div,(y+origin)/div,w/div,rows/div);
        let src0 = &dpb.refs[slot[a]].pixels[base..end];
        let src1 = if pair[b].0 < 0 { src0 } else { &dpb.refs[slot[b]].pixels[base..end] };
        plane(&mut out[dst..dst_end],src0,src1,width/div,region,[pair[a],pair[b]],
              [weight[a][p],weight[b][p]],denom[p],p != 0,depth,origin/div);
        base = end;
        dst = dst_end;
    }
    Some(())
}
