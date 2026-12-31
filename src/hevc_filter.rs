// ITU-T H.265 (09/2023) §§7.3.8.3, 8.7.2, 8.7.3. Main/Main 10 4:2:0,
// independent full CTU-row slices, no tiles. Work before cropping.
use crate::bits::Bits;
use crate::hevc_cabac::{Cabac, SAO_MERGE, SAO_TYPE};
use crate::hevc_dpb::Refs;
use crate::hevc_inter::Motion;
use crate::hevc_transform::chroma_qp;
#[cfg(feature = "simd")]
use std::simd::prelude::*;

// Table 8-12. The beta column consists of two linear ramps.
const TC: [i32;54] = [
    0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
    1,1,1,1,1,1,1,1,1,2,2,2,2,3,3,3,3,4,4,4,
    5,5,6,6,7,8,9,10,11,13,14,16,18,20,22,24,
];

fn beta(q: i32) -> i32 {
    if q < 16 { 0 } else if q < 29 { q-10 } else { 2*q.min(51)-38 }
}

fn tc(q: i32) -> i32 { TC[q.max(0).min(53) as usize] }
fn sample(x: i32, max: i32) -> u16 { x.max(0).min(max) as u16 }
fn bound(x: i32, r: i32) -> i32 { x.max(-r).min(r) }

// Gather both sides before writing any sample of this line. q is the first
// position on the right (vertical) or bottom (horizontal) side of the edge.
fn line(pix: &[u16], q: usize, d: usize) -> [i32;8] {
    let mut taps = [0;8];
    for k in 0..8 { taps[k] = pix[q-4*d+k*d] as i32; }
    taps
}

fn luma(pix: &mut [u16], at: usize, d: usize, step: usize, beta: i32, tc: i32, max: i32) {
    if beta == 0 || tc == 0 { return; }
    // One decision per four lines, based on the two outside lines only.
    let mut dp = 0;
    let mut dq = 0;
    let mut strong = true;
    for i in [at, at+3*step] {
        let [p3,p2,p1,p0,q0,q1,q2,q3] = line(pix,i,d);
        let a = (p2-2*p1+p0).abs();
        let b = (q2-2*q1+q0).abs();
        dp += a;
        dq += b;
        if 2*(a+b) >= beta/4 || (p3-p0).abs()+(q3-q0).abs() >= beta/8
            || (p0-q0).abs() >= (5*tc+1)/2 { strong = false; }
    }
    if dp+dq >= beta { return; }
    let side = (beta+beta/2)/8;
    for k in 0..4 {
        let i = at+step*k;
        let taps = line(pix,i,d);
        let [p3,p2,p1,p0,q0,q1,q2,q3] = taps;
        if strong {
            let target = [
                (2*p3+3*p2+p1+p0+q0+4)/8,
                (p2+p1+p0+q0+2)/4,
                (p2+2*p1+2*p0+2*q0+q1+4)/8,
                (p1+2*p0+2*q0+2*q1+q2+4)/8,
                (p0+q0+q1+q2+2)/4,
                (p0+q0+q1+3*q2+2*q3+4)/8,
            ];
            for j in 0..6 {
                let old = taps[j+1];
                pix[i-3*d+j*d] = (old+bound(target[j]-old,2*tc)) as u16;
            }
        } else {
            let delta = (9*(q0-p0)-3*(q1-p1)+8) >> 4;
            if delta.abs() >= 10*tc { continue; }
            let v = bound(delta,tc);
            pix[i-d] = sample(p0+v,max);
            pix[i] = sample(q0-v,max);
            if dp < side { pix[i-2*d] = sample(p1+bound(((p2+p0+1)/2-p1+v) >> 1, tc/2),max); }
            if dq < side { pix[i+d] = sample(q1+bound(((q2+q0+1)/2-q1-v) >> 1, tc/2),max); }
        }
    }
}

fn chroma(pix: &mut [u16], at: usize, d: usize, step: usize, tc: i32, max: i32) {
    if tc == 0 { return; }
    for k in 0..4 {
        let i = at+step*k;
        let p = pix[i-d] as i32;
        let q = pix[i] as i32;
        let delta = bound((4*(q-p) + pix[i-2*d] as i32 - pix[i+d] as i32+4) >> 3, tc);
        pix[i-d] = sample(p+delta,max);
        pix[i] = sample(q-delta,max);
    }
}

// Type (0=off, 1=band, 2=edge), first band or edge direction, signed offsets.
pub(crate) type Sao = (usize,usize,[i32;4]);
const OFF: Sao = (0,0,[0;4]);

fn params(b: &mut Bits<'_>, c: &mut Cabac, cr: bool, cb: Sao, depth: usize) -> Option<Sao> {
    // Cr shares the Cb type and edge direction but has independent offsets
    // and (for band mode) an independent first band.
    let kind = if cr { cb.0 } else if c.bin(b,SAO_TYPE)? == 0 { 0 } else { 1+c.bypass(b)? };
    if kind == 0 { return Some(OFF); }
    // Main and Main 10 signal native sample offsets, with no additional
    // scaling. The truncated-unary maximum is 7 and 31 respectively.
    let limit = (1 << (depth-5))-1;
    let mut values = [0i32;4];
    for v in &mut values {
        while *v < limit && c.bypass(b)? != 0 { *v += 1; }
    }
    let mut selector = 0;
    if kind == 1 {
        for v in &mut values { if *v != 0 && c.bypass(b)? != 0 { *v = -*v; } }
        for _ in 0..5 { selector = 2*selector+c.bypass(b)?; }
    } else {
        values[2] = -values[2];
        values[3] = -values[3];
        selector = if cr { cb.1 } else { 2*c.bypass(b)? + c.bypass(b)? };
    }
    Some((kind,selector,values))
}

fn sign(x: i32) -> i32 { (x > 0) as i32 - (x < 0) as i32 }

// An input sample is in 0..=1023 and |offset| <= 31. All intermediate
// signed values fit i16. Both this and the scalar tail read the same
// unmodified plane, including the halo at a CTU boundary.
#[cfg(feature = "simd")]
fn edge_row(src: &[u16], dst: &mut [u16], w: usize, start: usize, end: usize,
            d: usize, values: [i32;4], max: i32) -> usize {
    let mut i = start;
    while i+8 <= end {
        let v = u16x8::from_slice(&src[w+i..]).cast::<i16>();
        let a = u16x8::from_slice(&src[w+i-d..]).cast::<i16>();
        let b = u16x8::from_slice(&src[w+i+d..]).cast::<i16>();
        // True masks are -1, so lt - gt gives sign(v - neighbor).
        let class = v.simd_lt(a).to_simd() - v.simd_gt(a).to_simd()
                  + v.simd_lt(b).to_simd() - v.simd_gt(b).to_simd();
        let delta = (class.simd_eq(i16x8::splat(-2)).to_simd() & i16x8::splat(values[0] as i16))
                  | (class.simd_eq(i16x8::splat(-1)).to_simd() & i16x8::splat(values[1] as i16))
                  | (class.simd_eq(i16x8::splat(1)).to_simd() & i16x8::splat(values[2] as i16))
                  | (class.simd_eq(i16x8::splat(2)).to_simd() & i16x8::splat(values[3] as i16));
        let out = (v+delta).simd_max(i16x8::splat(0)).simd_min(i16x8::splat(max as i16));
        out.cast::<u16>().copy_to_slice(&mut dst[i..]);
        i += 8;
    }
    i
}

// src always includes an extra scanline on either side of the band.
// At picture or independent slice boundaries the missing side is never read.
fn offset(src: &[u16], dst: &mut [u16], w: usize, top: bool, bottom: bool, x: usize, lines: usize,
          n: usize, sao: Sao, depth: usize) {
    let (kind,selector,values) = sao;
    let max = (1 << depth)-1;
    if kind == 1 {
        let src = &src[w..];
        for j in 0..lines {
            let mut i = j*w+x;
            let end = j*w+(x+n).min(w);
            #[cfg(feature = "simd")]
            while i+8 <= end {
                let v = u16x8::from_slice(&src[i..]).cast::<i16>();
                let band = ((v >> i16x8::splat((depth-5) as i16)) - i16x8::splat(selector as i16))
                    & i16x8::splat(31);
                let mut delta = i16x8::splat(0);
                for k in 0..4 {
                    delta |= band.simd_eq(i16x8::splat(k as i16)).to_simd() & i16x8::splat(values[k] as i16);
                }
                let out = (v+delta).simd_max(i16x8::splat(0)).simd_min(i16x8::splat(max as i16));
                out.cast::<u16>().copy_to_slice(&mut dst[i..]);
                i += 8;
            }
            while i < end {
                let v = src[i] as usize;
                let band = ((v >> (depth-5))+32-selector) & 31;
                if band < 4 { dst[i] = sample(v as i32+values[band],max); }
                i += 1;
            }
        }
    } else if kind == 2 {
        // Vertical and diagonal EO need both neighboring rows. Horizontal
        // EO and band offsets remain valid on the slice's first/last line.
        let d = [1,w,w+1,w-1][selector];
        let mx = (selector != 1) as usize;
        let my = (selector != 0) as usize;
        let delta = [values[0],values[1],0,values[2],values[3]];
        for j in (top as usize)*my..lines-(bottom as usize)*my {
            let start = j*w+x.max(mx);
            let end = j*w+(x+n).min(w-mx);
            #[cfg(feature = "simd")]
            let start = edge_row(src,dst,w,start,end,d,values,max);
            for i in start..end {
                let v = src[w+i] as i32;
                let class = 2 + sign(v-src[w+i-d] as i32) + sign(v-src[w+i+d] as i32);
                dst[i] = sample(v+delta[class as usize],max);
            }
        }
    }
}

// One pair of bytes per 4x4 luma region: QP' (QP + QpBdOffsetY), then flags. The TU at the
// q-side determines whether its left/top edge is a transform boundary.
const LEFT: u8 = 1;
const TOP: u8 = 2;
const INTRA: u8 = 4;
const CODED: u8 = 8;

// §8.7.2.4: reference identity is independent of the list and its index.
// Resolve both predictions to full POCs. None is distinct from any POC,
// including -1, and preserves the difference between one and two vectors.
type Prediction = (Option<i32>,i32,i32);

fn predictions(pair: [(i32,i32,i32);2], refs: &Refs) -> Option<[Prediction;2]> {
    let mut out = [(None,0,0);2];
    if pair[0].0 == -1 && pair[1].0 == -1 { return None; }
    for list in 0..2 {
        let (index,dx,dy) = pair[list];
        if index == -1 { continue; }
        if index < 0 || index as usize >= refs.pocs[list].len() { return None; }
        out[list] = (Some(refs.pocs[list][index as usize]),dx,dy);
    }
    Some(out)
}

fn close(a: Prediction, b: Prediction) -> bool {
    a.0 == b.0 && (a.1 as i64-b.1 as i64).abs() < 4 && (a.2 as i64-b.2 as i64).abs() < 4
}

fn same_motion(p: [Prediction;2], q: [Prediction;2]) -> bool {
    // If both predictions use the same picture twice, either pairing of
    // vectors may satisfy the sub-pixel threshold. Test both, not just L0/L0.
    (close(p[0],q[0]) && close(p[1],q[1])) || (close(p[0],q[1]) && close(p[1],q[0]))
}

struct RowSlice {
    top: usize,
    bottom: usize,
    across: bool,
    deblock: bool,
    beta: i32,
    tc: i32,
}

pub struct Filter {
    w: usize,
    h: usize,
    depth: usize,
    size: usize,
    cols: usize,
    pub(crate) grid: Vec<(u8,u8)>,
    pub(crate) offsets: Vec<[Sao;3]>,
    enabled: [bool;3],
    slices: Vec<RowSlice>,
    pub(crate) valid: bool,
}

impl Filter {
    // WPP workers fill non-overlapping parts of the final map, including
    // merged entries. Recompute the picture-wide mask after the join.
    pub(crate) fn finish_rows(&mut self) {
        for v in &self.offsets {
            for plane in 0..3 { self.enabled[plane] |= v[plane].0 != 0; }
        }
    }

    pub fn new(width: usize, height: usize, ctb: usize, depth: usize) -> Filter {
        let valid = width > 0 && height > 0 && width <= 4096 && height <= 2160
            && width%8 == 0 && height%8 == 0 && ctb >= 4 && ctb <= 6 && (depth == 8 || depth == 10);
        let size = 1usize << ctb.min(6);
        let mut cols = 0;
        let mut grid = Vec::new();
        let mut offsets = Vec::new();
        if valid {
            cols = (width+size-1)/size;
            grid.resize(width*height/16, (0,0));
            offsets.resize(cols*((height+size-1)/size), [OFF;3]);
        }
        Filter { w: width, h: height, depth, size, cols, grid, offsets, enabled: [false;3],
                 slices: Vec::new(), valid }
    }

    // [top, bottom) in coded luma lines. Only the last CTU row may be short.
    pub fn begin_slice(&mut self, top: usize, bottom: usize, across: bool, deblock: bool,
                       beta: i32, tc: i32) -> Option<()> {
        let next = if let Some(prev) = self.slices.last() { prev.bottom } else { 0 };
        if !self.valid || top != next || bottom <= top || bottom > self.h
            || (bottom != self.h && bottom % self.size != 0)
            || beta < -12 || beta > 12 || tc < -12 || tc > 12 { return None; }
        self.slices.push(RowSlice { top, bottom, across, deblock, beta, tc });
        Some(())
    }

    pub fn sao(&mut self, b: &mut Bits<'_>, c: &mut Cabac, x: usize, y: usize,
               sao_y: bool, sao_c: bool) -> Option<()> {
        let slice = self.slices.last()?;
        if !self.valid || x >= self.w || y < slice.top || y >= slice.bottom
            || x%self.size != 0 || y%self.size != 0 { return None; }
        if !sao_y && !sao_c { return Some(()); }
        let k = y/self.size*self.cols + x/self.size;
        if x > 0 && c.bin(b,SAO_MERGE)? != 0 { self.offsets[k] = self.offsets[k-1]; }
        // A merge candidate must share the slice even when filtering across it is enabled.
        else if y > slice.top && c.bin(b,SAO_MERGE)? != 0 { self.offsets[k] = self.offsets[k-self.cols]; }
        else {
            let mut v = [OFF;3];
            if sao_y { v[0] = params(b,c,false,OFF,self.depth)?; }
            if sao_c {
                v[1] = params(b,c,false,OFF,self.depth)?;
                v[2] = params(b,c,true,v[1],self.depth)?;
            }
            for plane in 0..3 { if v[plane].0 != 0 { self.enabled[plane] = true; } }
            self.offsets[k] = v;
        }
        Some(())
    }

    pub fn mark(&mut self, x: usize, y: usize, log2: usize, qp: usize, intra: bool, nonzero: bool) {
        if !self.valid || log2 < 2 || log2 > 6 || qp > 51+6*(self.depth-8) || x >= self.w || y >= self.h
            || x%4 != 0 || y%4 != 0 || (1<<log2) > self.w-x || (1<<log2) > self.h-y {
            self.valid = false;
            return;
        }
        let n = 1usize << (log2-2);
        let flags = (intra as u8)*INTRA + (nonzero as u8)*CODED;
        for j in 0..n {
            let row = (y/4+j)*(self.w/4)+x/4;
            for i in 0..n {
                self.grid[row+i] = (qp as u8, flags | (i == 0) as u8*LEFT | (j == 0) as u8*TOP);
            }
        }
    }

    pub fn set_qp(&mut self, x: usize, y: usize, log2: usize, qp: usize) {
        if !self.valid || log2 < 2 || log2 > 6 || qp > 51+6*(self.depth-8) || x >= self.w || y >= self.h {
            self.valid = false;
            return;
        }
        let n = 1usize << log2;
        for j in y/4..(y+n).min(self.h)/4 {
            for i in x/4..(x+n).min(self.w)/4 { self.grid[j*(self.w/4)+i].0 = qp as u8; }
        }
    }

    fn deblock(&self, pixels: &mut [u16], motion: &Motion, vertical: bool, slice: &RowSlice,
               cb: i32, cr: i32, refs: &Refs) -> Option<()> {
        // The table indices use signed QP, not QP'. Scale the *thresholds*
        // after lookup; the filter's weights and rounding do not change.
        let bias = 6*(self.depth as i32-8);
        let scale = 1 << (self.depth-8);
        let max = (1 << self.depth)-1;
        // The lower slice owns the q side of a horizontal slice boundary.
        // Keep i and j in picture coordinates for chroma parity.
        let bo = slice.beta;
        let to = slice.tc;
        let (d,step,first,stop,from,until,flag) = if vertical {
            (1,self.w,1,self.w/8,slice.top/4,slice.bottom/4,LEFT)
        } else {
            let first = slice.top/8 + (slice.top == 0 || !slice.across) as usize;
            (self.w,1,first,slice.bottom/8,0,self.w/4,TOP)
        };
        // Vertical edges in different four-line bands are independent.
        // Keep the same left-to-right dependency within each band and
        // traverse both directions in raster order for cache locality.
        let (y0,y1,x0,x1) = if vertical { (from,until,first,stop) } else { (first,stop,from,until) };
        for row in y0..y1 {
            for col in x0..x1 {
                let (i,j) = if vertical { (col,row) } else { (row,col) };
                let (x,y) = if vertical { (8*i,4*j) } else { (4*j,8*i) };
                let q = y/4*(self.w/4) + x/4;
                let (q_qp,q_flags) = self.grid[q];
                let tu = q_flags & flag != 0;
                if !tu && !motion.edge(x,y,vertical) { continue; }
                let (p_qp,p_flags) = self.grid[q-if vertical { 1 } else { self.w/4 }];
                let average = (p_qp as usize+q_qp as usize+1)/2;
                let qp = average as i32-bias;
                let both = p_flags | q_flags;
                let intra = both & INTRA != 0;
                if !intra && !(tu && both & CODED != 0) {
                    let a = predictions(motion.pair(x,y),refs)?;
                    let neighbor = if vertical { motion.pair(x-4,y) } else { motion.pair(x,y-4) };
                    let b = predictions(neighbor,refs)?;
                    if same_motion(a,b) { continue; }
                }
                luma(pixels,y*self.w+x,d,step,beta(qp+bo)*scale,tc(qp+2*intra as i32+to)*scale,max);
                if intra && i%2 == 0 && j%2 == 0 {
                    let area = self.w*self.h;
                    let pos = area+(y/2)*(self.w/2)+x/2;
                    let (cd,cs) = if vertical { (1,self.w/2) } else { (self.w/2,1) };
                    // Use only the PPS offsets. Keep the existing 4:2:0
                    // table input cap at 57, including extreme positive offsets.
                    let qcb = chroma_qp(average,cb,self.depth) as i32-bias;
                    let qcr = chroma_qp(average,cr,self.depth) as i32-bias;
                    chroma(pixels,pos,cd,cs,tc(qcb+2+to)*scale,max);
                    chroma(pixels,pos+area/4,cd,cs,tc(qcr+2+to)*scale,max);
                }
            }
        }
        Some(())
    }

    // WPP publishes the unfiltered bottom edge before entering this pass.
    // All vertical edges stay inside the band. Horizontal luma edges read
    // [y-4, y+3], eight lines apart. Chroma reads at most two lines either
    // side every eight chroma lines, so only the top edge needs a later join.
    pub(crate) fn deblock_row(&self, pixels: &mut [u16], motion: &Motion, top: usize,
                              cb: i32, cr: i32, refs: &Refs) -> Option<()> {
        let s = self.slices.first()?;
        if !self.valid || top >= self.h || top%self.size != 0 || cb.abs() > 12 || cr.abs() > 12 {
            return None;
        }
        if s.deblock {
            let row = RowSlice { top, bottom: (top+self.size).min(self.h), across: false,
                                 deblock: true, beta: s.beta, tc: s.tc };
            for vertical in [true,false] {
                self.deblock(pixels,motion,vertical,&row,cb,cr,refs)?;
            }
        }
        Some(())
    }

    pub fn finish_deblock(&self, pixels: &mut [u16], motion: &Motion, cb: i32, cr: i32,
                 refs: &Refs, rows_done: bool) -> Option<()> {
        if !self.valid || pixels.len() != self.w*self.h*3/2 || self.slices.last()?.bottom != self.h {
            return None;
        }
        for v in [cb,cr] { if v < -12 || v > 12 { return None; } }
        if rows_done {
            if self.slices.len() != 1 { return None; }
            let s = &self.slices[0];
            if s.deblock {
                let mut top = self.size;
                while top < self.h {
                    let edge = RowSlice { top, bottom: top+8, across: true,
                                          deblock: true, beta: s.beta, tc: s.tc };
                    self.deblock(pixels,motion,false,&edge,cb,cr,refs)?;
                    top += self.size;
                }
            }
        } else {
            // Horizontal filtering sees both vertically filtered sides,
            // including adjacent slices that permit filtering across them.
            for vertical in [true,false] {
                for slice in &self.slices {
                    if slice.deblock { self.deblock(pixels,motion,vertical,slice,cb,cr,refs)?; }
                }
            }
        }
        Some(())
    }

    // Split only on CTU boundaries. Both neighbors are copied *before*
    // any worker changes the shared boundary of two disjoint sections.
    pub fn sao_section(&self, plane: usize, first: usize, dst: &mut [u16],
                       above: &[u16], below: &[u16]) {
        if !self.enabled[plane] { return; }
        let div = if plane == 0 { 1 } else { 2 };
        let (w,h,n) = (self.w/div,self.h/div,self.size/div);
        let stop = first+dst.len()/w;
        let mut source = vec![0u16;w*(n+2)];
        if first != 0 { source[..w].copy_from_slice(above); }
        for i in 0..self.slices.len() {
            let slice = &self.slices[i];
            // At a slice boundary the lower slice controls both sides.
            let top = if slice.across { 0 } else { slice.top/div };
            let next = i+1 < self.slices.len() && self.slices[i+1].across;
            let bottom = if next { h } else { slice.bottom/div };
            let mut y = first.max(slice.top/div);
            while y < stop.min(slice.bottom/div) {
                let lines = (stop-y).min(n);
                let pos = (y-first)*w;
                let end = pos+lines*w;
                let at = y/n*self.cols;
                let grid = &self.offsets[at..at+self.cols];
                if grid.iter().all(|cell| cell[plane].0 == 0) {
                    source[..w].copy_from_slice(&dst[end-w..end]);
                } else {
                    source[w..w+lines*w].copy_from_slice(&dst[pos..end]);
                    if y+lines < bottom {
                        let next = if end == dst.len() { below } else { &dst[end..end+w] };
                        source[w+lines*w..w+(lines+1)*w].copy_from_slice(next);
                    }
                    let area = &mut dst[pos..end];
                    for col in 0..self.cols {
                        let sao = grid[col][plane];
                        if sao.0 != 0 {
                            offset(&source,area,w,y == top,y+lines == bottom,col*n,lines,n,sao,self.depth);
                        }
                    }
                    source.copy_within(lines*w..(lines+1)*w,0);
                }
                y += lines;
            }
        }
    }
}
