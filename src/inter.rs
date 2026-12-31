// Progressive H.264 4:2:0. Keep both lists at luma 4x4 granularity, in raster
// order. A list index is local to this slice, an ID survives list rearrangement.
use crate::bits::Bits;
use crate::dpb::{Dpb, Header};
use crate::syntax::Syntax;
#[cfg(feature = "simd")]
use std::simd::prelude::*;

// Quarter-pel vector, ref_idx, saturated |mvd| for CABAC, direct flag + DPB slot.
// ref_idx -2 is not yet decoded; -1 is available but does not use this list.
// Preserve the slice-local ref_idx for prediction, but use the slot to look
// up a stable picture ID after another slice has reordered its own lists.
type Cell = (i16, i16, i8, u8, u8, u8);
const DIRECT: u8 = 128;
const EMPTY: Cell = (0, 0, -2, 0, 0, 0);
const UNUSED: Cell = (0, 0, -1, 0, 0, 0);

pub struct Motion {
    cols: usize,
    rows: usize,
    // Parallel slices use local rows for the current frame only. Inter
    // prediction and temporal direct always sample full reference pictures.
    row0: usize,
    ref_rows: usize,
    grid: Vec<[Cell; 2]>,
    first: usize,
    ids: [i32; 16],
}

fn median(a: i32, b: i32, c: i32) -> i32 {
    a.min(b).max(a.max(b).min(c))
}

fn ref_context(cell: Cell) -> bool { cell.2 > 0 && cell.5 & DIRECT == 0 }

// Return MB partition dimensions in units of four samples. The low two bits
// of each direction are the list-use mask (0 direct, 1 L0, 2 L1, 3 Bi).
fn partitions(b: &mut Bits<'_>, cabac: &mut Option<Syntax>, is_b: bool, kind: usize,
              dirs: &mut [usize;4], sizes: &mut [(usize,usize);4]) -> Option<(usize,usize)> {
    if is_b && (kind == 0 || kind == 100) {
        *dirs = [0;4];
        *sizes = [(2,2);4];
        return Some((2,2));
    }
    if (is_b && kind == 22) || (!is_b && (kind == 3 || kind == 4)) {
        for p in 0..4 {
            let sub = match cabac { Some(c) => c.sub_mb_type(b)?, None => b.ue()? };
            if is_b {
                if sub > 12 { return None; }
                if sub <= 3 {
                    dirs[p] = sub;
                    sizes[p] = (2,2);
                } else if sub < 10 {
                    dirs[p] = 1 + (sub-4)/2;
                    sizes[p] = if sub % 2 == 0 { (2,1) } else { (1,2) };
                } else {
                    dirs[p] = sub - 9;
                    sizes[p] = (1,1);
                }
            } else {
                if sub > 3 { return None; }
                sizes[p] = [(2,2),(2,1),(1,2),(1,1)][sub];
            }
        }
        return Some((2,2));
    }
    let shape = if is_b {
        if kind > 21 { return None; }
        if kind <= 3 {
            dirs[0] = kind;
            (4,4)
        } else {
            let uses = [(1,1),(2,2),(1,2),(2,1),(1,3),(2,3),(3,1),(3,2),(3,3)][(kind-4)/2];
            dirs[0] = uses.0;
            dirs[1] = uses.1;
            if kind % 2 == 0 { (4,2) } else { (2,4) }
        }
    } else {
        match kind { 0 => (4,4), 1 => (4,2), 2 => (2,4), _ => return None }
    };
    *sizes = [shape;4];
    Some(shape)
}

impl Motion {
    pub fn new(cols: usize, rows: usize, row0: usize, ref_rows: usize) -> Motion {
        let mut grid = Vec::new();
        if cols <= 256 && ref_rows <= 135 && row0 <= ref_rows && rows <= ref_rows-row0 {
            grid.resize(cols * rows * 16, [EMPTY;2]);
        }
        Motion { cols, rows, row0, ref_rows, grid, first: 0, ids: [-1;16] }
    }

    pub fn merge_rows(&mut self, other: &Motion, first: usize) -> Option<()> {
        let start = first*16;
        let end = start + other.grid.len();
        if self.cols != other.cols || self.rows != other.ref_rows
            || first != other.row0*self.cols || end > self.grid.len() { return None; }
        self.grid[start..end].copy_from_slice(&other.grid);
        // All lists address the same immutable DPB, even if reordered.
        for i in 0..16 {
            if other.ids[i] >= 0 { self.ids[i] = other.ids[i]; }
        }
        Some(())
    }

    // Slices cover consecutive macroblocks in raster order. Earlier cells
    // remain accessible to the loop filter and future co-located prediction.
    pub fn start_slice(&mut self, first: usize, dpb: &Dpb, header: &Header) -> Option<()> {
        // The DPB and both lists are immutable until the whole slice
        // has been decoded. Bind and validate them once, after reordering.
        if self.grid.is_empty() || first >= self.cols*self.rows || header.slice > 2 { return None; }
        self.first = first;
        if header.slice == 2 { return Some(()); }
        let lists = if header.slice == 1 { 2 } else { 1 };
        let expected = self.cols*self.ref_rows*384;
        for l in 0..lists {
            let active = &header.lists[l];
            if active.is_empty() || active.len() > 32 { return None; }
            for &slot in active {
                if slot >= self.ids.len() || slot >= dpb.refs.len() || dpb.refs[slot].pixels.len() != expected { return None; }
                self.ids[slot] = dpb.refs[slot].id;
            }
        }
        Some(())
    }

    pub fn cells(&self) -> usize { self.grid.len() }

    fn picture_id(&self, cell: Cell) -> i32 { self.ids[(cell.5 & !DIRECT) as usize] }

    pub fn edge_motion(&self, i: usize, list: usize) -> (i32, i32, i32) {
        if i >= self.grid.len() || list > 1 { return (-1,0,0); }
        let v = self.grid[i][list];
        if v.2 < 0 { return (-1,0,0); }
        (self.picture_id(v), v.0 as i32, v.1 as i32)
    }

    fn neighbor(&self, mb: usize, list: usize, x: i32, y: i32) -> Cell {
        if x < 0 || y < 0 || x as usize >= self.cols * 4 || y as usize >= self.rows * 4 {
            return EMPTY;
        }
        let col = x as usize;
        let row = y as usize;
        let address = (row / 4) * self.cols + col / 4;
        if address < self.first { return EMPTY; }
        let v = self.grid[row * self.cols * 4 + col][list];
        if v.2 == -2 && address < mb { UNUSED } else { v }
    }

    fn neighbors(&self, mb: usize, list: usize, x: i32, y: i32, w: i32) -> [Cell;3] {
        let a = self.neighbor(mb, list, x-1, y);
        let b = self.neighbor(mb, list, x, y-1);
        let mut c = self.neighbor(mb, list, x+w, y-1);
        if c.2 == -2 { c = self.neighbor(mb, list, x-1, y-1); }
        [a,b,c]
    }

    // Spatial neighbors do not change within this direct macroblock.
    // The co-located zero override below is still local to each quadrant.
    fn spatial(&self, mb: usize, h: &Header) -> Option<[Cell;2]> {
        let x = (mb % self.cols) * 4;
        let y = (mb / self.cols) * 4;
        let mut result = [(0i16,0i16,-1i8,0u8,0u8,DIRECT);2];
        for list in 0..2 {
            let ns = self.neighbors(mb, list, x as i32, y as i32, 4);
            let mut idx = 32i8;
            for v in ns { if v.2 >= 0 { idx = idx.min(v.2); } }
            if idx == 32 { continue; }
            if idx as usize >= h.lists[list].len() { return None; }
            let (mx,my) = predictor(ns, idx, 4, 4, 0, false);
            result[list] = (mx,my,idx,0,0,DIRECT);
        }
        if result[0].2 < 0 && result[1].2 < 0 {
            result = [(0,0,0,0,0,DIRECT);2];
        }
        Some(result)
    }

    fn direct(&self, mb: usize, part: usize, dpb: &Dpb, h: &Header,
              spatial: Option<[Cell;2]>) -> Option<[Cell;2]> {
        let x = (mb % self.cols) * 4;
        let y = (mb / self.cols) * 4;
        // direct_8x8_inference_flag=1: use outer corner of each 8x8 quadrant.
        let at = (self.row0*4+y+3*(part/2))*self.cols*4 + x+3*(part%2);
        let future = &dpb.refs[h.lists[1][0]];
        if at >= future.motion.grid.len() { return None; }
        let pair = future.motion.grid[at];
        let l = if pair[0].2 >= 0 { 0 } else { 1 };
        let co = pair[l];
        let mut result = [(0i16,0i16,-1i8,0u8,0u8,DIRECT);2];
        if let Some(mut base) = spatial {
            if co.2 == 0 && (co.0 as i32).abs() <= 1 && (co.1 as i32).abs() <= 1 {
                for v in &mut base {
                    if v.2 == 0 { v.0 = 0; v.1 = 0; }
                }
            }
            return Some(base);
        } else if co.2 < 0 {
            result = [(0,0,0,0,0,DIRECT);2];
        } else {
            let reference_id = future.motion.picture_id(co);
            let mut idx = 0;
            while idx < h.lists[0].len() && dpb.refs[h.lists[0][idx]].id != reference_id { idx += 1; }
            if idx >= h.lists[0].len() { return None; }
            let past = dpb.refs[h.lists[0][idx]].poc;
            let td = (future.poc - past).max(-128).min(127);
            let tb = (h.poc - past).max(-128).min(127);
            let scale = if td == 0 { 256 } else {
                let tx = (16384 + (td/2).abs()) / td;
                ((tb*tx+32) >> 6).max(-1024).min(1023)
            };
            let vx = (scale*co.0 as i32 + 128) >> 8;
            let vy = (scale*co.1 as i32 + 128) >> 8;
            let wx = vx-co.0 as i32;
            let wy = vy-co.1 as i32;
            if vx < -32768 || vx > 32767 || vy < -32768 || vy > 32767
                || wx < -32768 || wx > 32767 || wy < -32768 || wy > 32767 { return None; }
            result[0] = (vx as i16,vy as i16,idx as i8,0,0,DIRECT);
            result[1] = (wx as i16,wy as i16,0,0,0,DIRECT);
        }
        Some(result)
    }

    pub fn predict(&mut self, bits: &mut Bits<'_>, cabac: &mut Option<Syntax>, mb: usize,
                   kind: usize, dpb: &Dpb, header: &Header, output: &mut [u8]) -> Option<bool> {
        if self.grid.is_empty() || mb < self.first || mb >= self.cols*self.rows || header.slice > 1 { return None; }
        let is_b = header.slice == 1;
        let lists = if is_b { 2 } else { 1 };
        if output.len() < self.cols*self.rows*384 { return None; }
        let x0 = (mb % self.cols) * 4;
        let y0 = (mb / self.cols) * 4;
        if !is_b && kind == 100 {
            let ns = self.neighbors(mb,0,x0 as i32,y0 as i32,4);
            let (dx,dy) = predictor(ns,0,4,4,0,true);
            self.full(mb,dpb,header,[(dx,dy,0,0,0,0),EMPTY],output);
            return Some(true);
        }
        let mut dirs = [1usize;4];
        let mut sizes = [(4usize,4usize);4];
        let (pw,ph) = partitions(bits, cabac, is_b, kind, &mut dirs, &mut sizes)?;
        let count = 16/(pw*ph);
        // Direct inference is at MB level, not relative to earlier sub-blocks.
        let mut direct = [[UNUSED;2];4];
        let mut spatial = None;
        for p in 0..count {
            if dirs[p] == 0 {
                if header.spatial && spatial.is_none() { spatial = Some(self.spatial(mb,header)?); }
                direct[p] = self.direct(mb,p,dpb,header,spatial)?;
            }
        }
        // B_Direct_16x16 and B_Skip carry no partition syntax. Infer all
        // four corners first, then share one prediction if both lists agree.
        if is_b && (kind == 0 || kind == 100) {
            let mut uniform = true;
            for p in 1..4 {
                for l in 0..2 {
                    let a = direct[0][l];
                    let b = direct[p][l];
                    if a.0 != b.0 || a.1 != b.1 || a.2 != b.2 { uniform = false; }
                }
            }
            if uniform {
                self.full(mb,dpb,header,direct[0],output);
                return Some(true);
            }
        }
        // All list indices precede all differences. Keep these in a local map
        // until motion vectors are available so future C neighbors stay absent.
        let mut refs = [[-1i8;4];2];
        for l in 0..lists {
            let n = header.lists[l].len();
            for p in 0..count {
                if dirs[p] & (1<<l) == 0 { continue; }
                let x = (p*pw) % 4;
                let y = (p*pw / 4)*ph;
                let idx = if n == 1 || (!is_b && kind == 4) { 0 }
                else if let Some(c) = cabac {
                    let a = if x > 0 { refs[l][p-1] > 0 } else {
                        ref_context(self.neighbor(mb,l,x0 as i32-1,(y0+y) as i32))
                    };
                    let b = if y > 0 { refs[l][p-4/pw] > 0 } else {
                        ref_context(self.neighbor(mb,l,(x0+x) as i32,y0 as i32-1))
                    };
                    c.ref_idx(bits, a as usize + 2*b as usize)?
                } else if n == 2 { 1-bits.take(1)? } else { bits.ue()? };
                if idx >= n { return None; }
                refs[l][p] = idx as i8;
            }
        }
        let mut allow8 = true;
        for l in 0..lists {
            for p in 0..count {
                let px = x0 + (p * pw) % 4;
                let py = y0 + (p * pw / 4) * ph;
                let (w,h) = sizes[p];
                if w < 2 || h < 2 { allow8 = false; }
                for s in 0..(pw*ph)/(w*h) {
                    let x = px + (s*w) % pw;
                    let y = py + (s*w / pw) * h;
                    let idx = refs[l][p];
                    let mut cell = if dirs[p] == 0 { direct[p][l] } else if idx < 0 { UNUSED } else {
                        let ns = self.neighbors(mb,l,x as i32,y as i32,w as i32);
                        let (mx,my) = predictor(ns,idx,w,h,p,false);
                        let (dx,dy) = if let Some(c) = cabac {
                            let ax = ns[0].3 as usize + ns[1].3 as usize;
                            let ay = ns[0].4 as usize + ns[1].4 as usize;
                            (c.mvd(bits,0,ax)?, c.mvd(bits,1,ay)?)
                        } else { (bits.se()?,bits.se()?) };
                        let vx = mx as i64 + dx as i64;
                        let vy = my as i64 + dy as i64;
                        if vx < -32768 || vx > 32767 || vy < -32768 || vy > 32767 { return None; }
                        (vx as i16,vy as i16,idx,(dx as i64).abs().min(33) as u8,
                         (dy as i64).abs().min(33) as u8,0)
                    };
                    if cell.2 >= 0 { cell.5 |= header.lists[l][cell.2 as usize] as u8; }
                    for j in y..y+h {
                        for i in x..x+w { self.grid[j*self.cols*4+i][l] = cell; }
                    }
                }
            }
        }
        for p in 0..count {
            let px = x0 + (p*pw) % 4;
            let py = y0 + (p*pw/4)*ph;
            let (w,h) = sizes[p];
            for s in 0..(pw*ph)/(w*h) {
                let x = px + (s*w) % pw;
                let y = py + (s*w / pw) * h;
                let pair = self.grid[y*self.cols*4+x];
                self.block(x,y,w,h,dpb,header,pair,output);
            }
        }
        Some(allow8)
    }

    fn full(&mut self, mb: usize, dpb: &Dpb, header: &Header, mut pair: [Cell;2], output: &mut [u8]) {
        let x = (mb % self.cols) * 4;
        let y = (mb / self.cols) * 4;
        for l in 0..2 {
            if pair[l].2 >= 0 { pair[l].5 |= header.lists[l][pair[l].2 as usize] as u8; }
        }
        for j in y..y+4 {
            let start = j*self.cols*4+x;
            self.grid[start..start+4].fill(pair);
        }
        if pair[0].0 | pair[0].1 | pair[1].0 | pair[1].1 != 0 {
            self.block(x,y,4,4,dpb,header,pair,output);
            return;
        }
        // A co-located prediction needs no interpolation or bounds
        // extension. An inactive list can share the active reference
        // because combine gives it zero weight on every plane.
        let a = if pair[0].2 >= 0 { pair[0] } else { pair[1] };
        let b = if pair[1].2 >= 0 { pair[1] } else { pair[0] };
        let left = &dpb.refs[(a.5 & !DIRECT) as usize].pixels;
        let right = &dpb.refs[(b.5 & !DIRECT) as usize].pixels;
        for plane in 0..3 {
            let size = if plane == 0 { 16 } else { 8 };
            let stride = self.cols*size;
            let area = if plane == 0 { 0 } else { (plane+3)*stride*size };
            let at = (y/4*stride+x/4)*size;
            let pos = self.ref_rows*area + self.row0*stride*size + at;
            let from = [(&left[pos..],stride),(&right[pos..],stride)];
            header.combine(plane,pair[0].2,pair[1].2,&from,output,
                           self.rows*area+at,stride,size,size);
        }
    }

    fn block(&self, x: usize, y: usize, w: usize, h: usize, dpb: &Dpb,
             header: &Header, pair: [Cell;2], output: &mut [u8]) {
        let mut temp = [[0u8;256];2];
        for plane in 0..3 {
            let unit = if plane == 0 { 4 } else { 2 };
            let stride = self.cols*4*unit;
            let rows = self.rows*4*unit;
            let base = if plane == 0 { 0 } else { (plane+3)*stride*rows };
            let ref_rows = self.ref_rows*4*unit;
            let ref_base = if plane == 0 { 0 } else { (plane+3)*stride*ref_rows };
            let mut samples: [(&[u8],usize);2] = [(&[],0);2];
            for (l,tile) in temp.iter_mut().enumerate() {
                let v = pair[l];
                if v.2 >= 0 {
                    let src = &dpb.refs[(v.5 & !DIRECT) as usize].pixels;
                    let mx = v.0 as i32;
                    let my = v.1 as i32;
                    let sy = (self.row0*4+y)*unit;
                    // An in-bounds integer prediction can be copied
                    // or blended straight from the reference plane.
                    let shift = if plane == 0 { 2 } else { 3 };
                    if (mx | my) & ((1 << shift)-1) == 0 {
                        let col = (x*unit) as i32 + (mx >> shift);
                        let row = sy as i32 + (my >> shift);
                        if col >= 0 && row >= 0 && col as usize+w*unit <= stride
                            && row as usize+h*unit <= ref_rows {
                            let from = ref_base + row as usize*stride + col as usize;
                            samples[l] = (&src[from..],stride);
                            continue;
                        }
                    }
                    compensate(src, tile, ref_base, stride, ref_rows,
                               x*unit, sy, w*unit, h*unit, (mx,my), plane != 0);
                }
                samples[l] = (tile,w*unit);
            }
            header.combine(plane, pair[0].2, pair[1].2, &samples, output,
                           base+y*unit*stride+x*unit, stride, w*unit, h*unit);
        }
    }
}

fn predictor(ns: [Cell;3], idx: i8, w: usize, h: usize, part: usize, skip: bool) -> (i16,i16) {
    let a = ns[0];
    let mut b = ns[1];
    let mut c = ns[2];
    if skip && (a.2 == -2 || b.2 == -2 || (a.2 == 0 && a.0 == 0 && a.1 == 0)
        || (b.2 == 0 && b.0 == 0 && b.1 == 0)) { return (0,0); }
    if b.2 == -2 && c.2 == -2 { b = a; c = a; }
    if (w == 4 && h == 2) || (w == 2 && h == 4) {
        let preferred = if w == 4 && part == 0 { b } else if w == 2 && part == 1 { c } else { a };
        if preferred.2 == idx { return (preferred.0,preferred.1); }
    }
    if a.2 == idx && b.2 != idx && c.2 != idx { return (a.0,a.1); }
    if a.2 != idx && b.2 == idx && c.2 != idx { return (b.0,b.1); }
    if a.2 != idx && b.2 != idx && c.2 == idx { return (c.0,c.1); }
    (median(a.0 as i32,b.0 as i32,c.0 as i32) as i16,
     median(a.1 as i32,b.1 as i32,c.1 as i32) as i16)
}

// H.264 §8.4.2.2. Keep unrounded six-tap results for the diagonal half-pel.
fn six(t: &[u8], i: usize, d: usize) -> i32 {
    t[i] as i32 + t[i+5*d] as i32 - 5*(t[i+d] as i32 + t[i+4*d] as i32)
        + 20*(t[i+2*d] as i32 + t[i+3*d] as i32)
}

fn half(raw: i32) -> i32 { ((raw + 16) >> 5).max(0).min(255) }

// One six-tap sum fits i16 (-2550..10710). Diagonal filtering uses
// those unrounded sums in a wider second pass.
#[cfg(feature = "simd")]
#[inline(always)]
fn six8(t: &[u8], i: usize, d: usize) -> i16x8 {
    let p = |j: usize| u8x8::from_slice(&t[i+j*d..]).cast::<i16>();
    p(0)+p(5)-i16x8::splat(5)*(p(1)+p(4))+i16x8::splat(20)*(p(2)+p(3))
}

#[cfg(feature = "simd")]
#[inline(always)]
fn half8(raw: i16x8) -> i16x8 {
    ((raw+i16x8::splat(16)) >> i16x8::splat(5))
        .simd_max(i16x8::splat(0)).simd_min(i16x8::splat(255))
}

fn diagonal(src: &[u8], dst: &mut [u8], stride: usize, w: usize, h: usize, fx: i32, fy: i32) {
    let mut hor = [0i32; 16*21];
    for j in 0..h+5 {
        let mut i = 0;
        #[cfg(feature = "simd")]
        while i+8 <= w {
            six8(src,j*stride+i,1).cast::<i32>().copy_to_slice(&mut hor[j*16+i..]);
            i += 8;
        }
        while i < w {
            hor[j*16+i] = six(src, j*stride+i, 1);
            i += 1;
        }
    }
    for j in 0..h {
        let mut i = 0;
        #[cfg(feature = "simd")]
        while i+8 <= w {
            let k = j*16+i;
            let p = |r: usize| i32x8::from_slice(&hor[k+r*16..]);
            let raw = p(0)+p(5)-i32x8::splat(5)*(p(1)+p(4))+i32x8::splat(20)*(p(2)+p(3));
            let center = ((raw+i32x8::splat(512)) >> i32x8::splat(10))
                .simd_max(i32x8::splat(0)).simd_min(i32x8::splat(255)).cast::<i16>();
            let value = if fy != 2 {
                (center+half8(p(2+(fy/2) as usize).cast::<i16>())+i16x8::splat(1)) >> i16x8::splat(1)
            } else if fx != 2 {
                let side = six8(src,j*stride+i+2+(fx/2) as usize,stride);
                (center+half8(side)+i16x8::splat(1)) >> i16x8::splat(1)
            } else { center };
            value.cast::<u8>().copy_to_slice(&mut dst[j*w+i..]);
            i += 8;
        }
        while i < w {
            let k = j*16+i;
            let raw = hor[k]+hor[k+80] - 5*(hor[k+16]+hor[k+64]) + 20*(hor[k+32]+hor[k+48]);
            let center = ((raw+512) >> 10).max(0).min(255);
            let value = if fy != 2 {
                (center + half(hor[k+16*(2+(fy/2) as usize)]) + 1) >> 1
            } else if fx != 2 {
                (center + half(six(src,j*stride+i+2+(fx/2) as usize,stride)) + 1) >> 1
            } else { center };
            dst[j*w+i] = value as u8;
            i += 1;
        }
    }
}

// src starts at the first tap. Interior blocks read directly from the
// reference plane. Only axes that actually interpolate need a halo.
fn interpolate(src: &[u8], dst: &mut [u8], stride: usize, w: usize, h: usize,
               fx: i32, fy: i32, chroma: bool) {
    if fx == 0 && fy == 0 {
        for j in 0..h {
            dst[j*w..j*w+w].copy_from_slice(&src[j*stride..j*stride+w]);
        }
    } else if chroma {
        let dx = (fx != 0) as usize;
        let dy = if fy == 0 { 0 } else { stride };
        let a = (8-fx)*(8-fy);
        let b = fx*(8-fy);
        let c = (8-fx)*fy;
        let d = fx*fy;
        for j in 0..h {
            let t = &src[j*stride..j*stride+w+dx];
            let u = &src[j*stride+dy..j*stride+dy+w+dx];
            #[cfg(feature = "simd")]
            if w == 8 {
                let sum = i16x8::splat(a as i16)*u8x8::from_slice(t).cast::<i16>()
                    + i16x8::splat(b as i16)*u8x8::from_slice(&t[dx..]).cast::<i16>()
                    + i16x8::splat(c as i16)*u8x8::from_slice(u).cast::<i16>()
                    + i16x8::splat(d as i16)*u8x8::from_slice(&u[dx..]).cast::<i16>();
                let v = (sum+i16x8::splat(32)) >> i16x8::splat(6);
                v.cast::<u8>().copy_to_slice(&mut dst[j*w..]);
                continue;
            }
            for i in 0..w {
                let sum = a*t[i] as i32 + b*t[i+dx] as i32 + c*u[i] as i32 + d*u[i+dx] as i32;
                dst[j*w+i] = ((sum+32) >> 6) as u8;
            }
        }
    } else if fx == 0 || fy == 0 {
        let step = if fx == 0 { stride } else { 1 };
        let phase = fx + fy;
        let near = (2+(phase/2) as usize)*step;
        for j in 0..h {
            let mut i = 0;
            #[cfg(feature = "simd")]
            while i+8 <= w {
                let k = j*stride+i;
                let b = half8(six8(src,k,step));
                let v = if phase == 2 { b } else {
                    (b+u8x8::from_slice(&src[k+near..]).cast::<i16>()+i16x8::splat(1)) >> i16x8::splat(1)
                };
                v.cast::<u8>().copy_to_slice(&mut dst[j*w+i..]);
                i += 8;
            }
            while i < w {
                let k = j*stride+i;
                let b = half(six(src,k,step));
                let v = if phase == 2 { b } else { (b+src[k+near] as i32+1) >> 1 };
                dst[j*w+i] = v as u8;
                i += 1;
            }
        }
    } else if fx == 2 || fy == 2 {
        diagonal(src,dst,stride,w,h,fx,fy);
    } else {
        // Two odd phases average the axial half-pels, with no diagonal pass.
        let dx = 2+(fx/2) as usize;
        let dy = (2+(fy/2) as usize)*stride;
        for j in 0..h {
            let mut i = 0;
            #[cfg(feature = "simd")]
            while i+8 <= w {
                let k = j*stride+i;
                let a = half8(six8(src,k+dy,1));
                let b = half8(six8(src,k+dx,stride));
                let v = (a+b+i16x8::splat(1)) >> i16x8::splat(1);
                v.cast::<u8>().copy_to_slice(&mut dst[j*w+i..]);
                i += 8;
            }
            while i < w {
                let k = j*stride+i;
                let a = half(six(src,k+dy,1));
                let b = half(six(src,k+dx,stride));
                dst[j*w+i] = ((a+b+1) >> 1) as u8;
                i += 1;
            }
        }
    }
}

fn compensate(src: &[u8], dst: &mut [u8], base: usize, stride: usize, rows: usize,
              x: usize, y: usize, w: usize, h: usize, mv: (i32, i32), chroma: bool) {
    // Arithmetic shifts give floor and a nonnegative phase even for negative MVs.
    let shift = if chroma { 3 } else { 2 };
    let fx = mv.0 & ((1 << shift) - 1);
    let fy = mv.1 & ((1 << shift) - 1);
    let pad = if chroma { 0 } else { 2 };
    let sx = x as i32 + (mv.0 >> shift) - if fx == 0 { 0 } else { pad };
    let sy = y as i32 + (mv.1 >> shift) - if fy == 0 { 0 } else { pad };
    let extra = (2*pad+1) as usize;
    let cols = w + if fx == 0 { 0 } else { extra };
    let lines = h + if fy == 0 { 0 } else { extra };
    if sx >= 0 && sy >= 0 && sx as usize+cols <= stride && sy as usize+lines <= rows {
        let start = base+sy as usize*stride+sx as usize;
        interpolate(&src[start..],dst,stride,w,h,fx,fy,chroma);
    } else {
        // Only the border path needs a replicated tile, at most 16+5 square.
        let mut tile = [0u8;21*21];
        for j in 0..lines {
            let row = (sy+j as i32).max(0).min(rows as i32-1) as usize;
            for i in 0..cols {
                let col = (sx+i as i32).max(0).min(stride as i32-1) as usize;
                tile[j*21+i] = src[base+row*stride+col];
            }
        }
        interpolate(&tile,dst,21,w,h,fx,fy,chroma);
    }
}
