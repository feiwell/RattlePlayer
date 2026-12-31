// ITU-T H.265 §§7.3.8.6, 8.5, 9.3. P/B prediction unit syntax. All
// vectors are in quarter-luma units; indices refer to the current lists.
use crate::bits::Bits;
use crate::hevc_cabac::{Cabac, INTER_DIR, MERGE_FLAG, MERGE_IDX, PART_MODE, REF_L0, MVD0, MVD1, MVP};
use crate::hevc_dpb::{Dpb, Refs};
use crate::hevc_mc;
use crate::hevc_mv::Field;
use crate::hevc_params::{Header, Params};

type Vector = (i32,i32);
type Rect = (usize,usize,usize,usize);
type Pair = [(i32,i32,i32);2];

pub struct Motion {
    pub field: Field,
    full: bool,
}

fn partitions(b: &mut Bits<'_>, c: &mut Cabac, x: usize, y: usize, n: usize,
              skip: bool, smallest: bool, amp: bool, rects: &mut [Rect;4]) -> Option<usize> {
    if skip || c.bin(b, PART_MODE)? != 0 {
        rects[0] = (x,y,n,n);
        return Some(1);
    }
    let horizontal = c.bin(b, PART_MODE+1)? != 0;
    if smallest && !horizontal && n > 8 && c.bin(b, PART_MODE+2)? == 0 {
        for i in 0..4 { rects[i] = (x+i%2*(n/2), y+i/2*(n/2), n/2, n/2); }
        return Some(4);
    }
    let mut split = n/2;
    if !smallest && amp && c.bin(b, PART_MODE+3)? == 0 {
        split = if c.bypass(b)? == 0 { n/4 } else { 3*n/4 };
    }
    if horizontal {
        rects[0] = (x,y,n,split);
        rects[1] = (x,y+split,n,n-split);
    } else {
        rects[0] = (x,y,split,n);
        rects[1] = (x+split,y,n-split,n);
    }
    Some(2)
}

fn difference(b: &mut Bits<'_>, c: &mut Cabac) -> Option<Vector> {
    // The two nonzero flags precede *both* greater-than-one flags. The
    // remaining magnitude and sign, however, are read component by component.
    let mut d = [0i32;2];
    for i in 0..2 { d[i] = c.bin(b, MVD0)? as i32; }
    for i in 0..2 {
        if d[i] != 0 { d[i] += c.bin(b, MVD1+1)? as i32; }
    }
    for i in 0..2 {
        if d[i] == 0 { continue; }
        if d[i] == 2 {
            // 2 + EG1 = 2^width + suffix, up to the signed 16-bit limit.
            let mut width = 1;
            while c.bypass(b)? != 0 {
                width += 1;
                if width > 15 { return None; }
            }
            let mut magnitude = 1i32;
            for _ in 0..width { magnitude = 2*magnitude + c.bypass(b)? as i32; }
            d[i] = magnitude;
        }
        if c.bypass(b)? != 0 { d[i] = -d[i]; }
        if d[i] < -32768 || d[i] > 32767 { return None; }
    }
    Some((d[0],d[1]))
}

fn add(a: i32, d: i32) -> i32 { ((a+d+32768) & 65535) - 32768 }

// Tables 9-47 and 9-48. The bit mask is 1 for L0, 2 for L1 and 3 for Bi.
// 4x8 and 8x4 PUs have only a single list selection bin, never a Bi flag.
fn direction(b: &mut Bits<'_>, c: &mut Cabac, pu: Rect, depth: usize) -> Option<usize> {
    if pu.2+pu.3 != 12 && c.bin(b,INTER_DIR+depth)? != 0 { return Some(3); }
    Some(1+c.bin(b,INTER_DIR+4)?)
}

// ref_idx_l0 and ref_idx_l1 share the two adaptive contexts (Table 9-18).
// Both reference and merge indices use truncated unary coding; only merge
// goes into bypass mode immediately after its first bin.
fn index(b: &mut Bits<'_>, c: &mut Cabac, count: usize, merge: bool) -> Option<usize> {
    if count == 0 || count > 15 { return None; }
    let mut i = 0;
    while i+1 < count {
        let bit = if merge && i == 0 { c.bin(b,MERGE_IDX)? }
                  else if !merge && i < 2 { c.bin(b,REF_L0+i)? }
                  else { c.bypass(b)? };
        if bit == 0 { break; }
        i += 1;
    }
    Some(i)
}

impl Motion {
    pub fn new(width: usize, height: usize, ctb: usize) -> Motion {
        Motion { field: Field::new(width,height,ctb), full: true }
    }

    pub fn full(&self) -> bool { self.full }

    pub fn pair(&self, x: usize, y: usize) -> Pair { self.field.pair(x,y) }

    pub fn edge(&self, x: usize, y: usize, vertical: bool) -> bool {
        self.field.edge(x,y,vertical)
    }

    fn explicit(&self, b: &mut Bits<'_>, c: &mut Cabac, pu: Rect, depth: usize,
                h: &Header, dpb: &Dpb, refs: &Refs) -> Option<Pair> {
        let mask = if h.b_slice { direction(b,c,pu,depth)? } else { 1 };
        let mut pair = [(-1,0,0);2];
        for list in 0..2 {
            if mask & (1<<list) == 0 { continue; }
            let r = index(b,c,refs.lists[list].len(),false)?;
            // A zero L1 difference is inferred only in Bi mode. The MVP
            // selector remains present, even when the difference is inferred.
            let d = if list == 1 && mask == 3 && h.mvd_l1_zero { (0,0) }
                    else { difference(b,c)? };
            let m = self.field.amvp(pu,list,r,c.bin(b,MVP)?,h,dpb,refs)?;
            pair[list] = (r as i32,add(m.0,d.0),add(m.1,d.1));
        }
        Some(pair)
    }

    // True iff merge implies rqt_root_cbf for a full-size PU (including skip).
    pub fn predict(&mut self, b: &mut Bits<'_>, c: &mut Cabac, x: usize, y: usize,
                   log2: usize, skip: bool, p: &Params, h: &Header, dpb: &Dpb,
                   refs: &Refs, out: &mut [u16]) -> Option<bool> {
        if p.min_cb < 3 || log2 < p.min_cb || log2 > p.ctb || p.ctb > 6
            || h.merge == 0 || h.merge > 5 || (x|y) & 3 != 0 { return None; }
        let n = 1usize << log2;
        if x >= p.width || y >= p.height || n > p.width-x || n > p.height-y { return None; }
        let mut rects = [(0usize,0usize,0usize,0usize);4];
        let count = partitions(b,c,x,y,n,skip,p.min_cb == log2,p.amp,&mut rects)?;
        self.full = count == 1;
        let mut implied = false;
        for i in 0..count {
            let pu = rects[i];
            let pair = if skip || c.bin(b,MERGE_FLAG)? != 0 {
                implied = self.full;
                let idx = index(b,c,h.merge,true)?;
                let second = i == 1 && count == 2;
                self.field.merge(pu,idx,second && pu.0 != x,second && pu.1 != y,h,dpb,refs)?
            } else {
                self.explicit(b,c,pu,p.ctb-log2,h,dpb,refs)?
            };
            hevc_mc::compensate(out,p.width,p.height,pu,pair,h,dpb,refs,p.depth,self.field.origin)?;
            self.field.put(pu,pair)?;
        }
        Some(implied)
    }
}
