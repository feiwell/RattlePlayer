// HEVC §§8.5.3.2.2–9: spatial candidates in the current slice, temporal
// candidates in the full reference picture.
// A reference index belongs to the picture that signalled it. Inter-picture
// comparisons and temporal scaling must use that picture's stored POC lists.
use crate::hevc_dpb::{Dpb, Refs};
use crate::hevc_params::Header;

type Rect = (usize,usize,usize,usize);
type Vector = (i32,i32);
type Pair = [(i32,i32,i32);2]; // reference index, quarter-luma x and y
const OFF: (i32,i32,i32) = (-1,0,0);
const EMPTY: Pair = [OFF;2];

// Four i16 components and two bytes. Each byte holds refIdx+1 (0 if not
// predicted); its high bit marks the PU's left or upper boundary for filtering.
pub(crate) type Cell = (i16,i16,i16,i16,u8,u8);
pub struct Field {
    width: usize,
    height: usize,
    ctb: usize,
    // Local WPP rows use the same horizontal origin. Temporal candidates
    // and motion compensation always address complete reference frames.
    pub(crate) origin: usize,
    pub(crate) cells: Vec<Cell>,
}

fn component(v: i32, factor: i32) -> i32 {
    let product = v*factor;
    // Round ties towards zero on both sides of zero (8-207).
    ((product + 127 + (product < 0) as i32) >> 8).max(-32768).min(32767)
}

fn scale(mv: Vector, source: i64, target: i64) -> Option<Vector> {
    if source == 0 { return None; }
    if source == target { return Some(mv); }
    let td = source.max(-128).min(127) as i32;
    let tb = target.max(-128).min(127) as i32;
    let inverse = (16384 + td.abs()/2)/td;
    let factor = ((tb*inverse + 32) >> 6).max(-4096).min(4095);
    Some((component(mv.0,factor),component(mv.1,factor)))
}

// Search all locations for an exact POC match first, trying the requested
// list before the opposite list at *each* location. A separate pass may then
// scale a short-term vector that references a different picture.
fn spatial(candidates: &[Pair], list: usize, target: i32, refs: &Refs, scaled: bool) -> Option<Vector> {
    for pair in candidates {
        for l in [list,1-list] {
            let (idx,x,y) = pair[l];
            if idx < 0 { continue; }
            let from = *refs.pocs[l].get(idx as usize)?;
            if from == target { return Some((x,y)); }
            if scaled {
                return scale((x,y), refs.poc as i64-from as i64, refs.poc as i64-target as i64);
            }
        }
    }
    None
}

fn temporal(pu: Rect, list: usize, target: i32, h: &Header, dpb: &Dpb, refs: &Refs) -> Option<Vector> {
    if !h.tmvp || h.col_list > 1 { return None; }
    let slot = *refs.lists[h.col_list].get(h.col_index)?;
    let col = dpb.refs.get(slot)?;
    let field = &col.motion.field;
    let (x,y,w,height) = pu;
    // C0 must lie inside the picture and on this CTU row. C1 is the
    // fallback. The collocated field is sampled at 16x16-aligned positions.
    let mut pair = EMPTY;
    if x+w < field.width && y+height < field.height && y >> field.ctb == (y+height) >> field.ctb {
        pair = field.pair((x+w)&!15,(y+height)&!15);
    }
    if pair == EMPTY { pair = field.pair((x+w/2)&!15,(y+height/2)&!15); }
    let l = if pair[0].0 < 0 { 1 } else if pair[1].0 < 0 { 0 } else {
        // NoBackwardPredFlag: when any active POC lies in the future,
        // select list N = collocated_from_l0_flag, i.e. 1 - col_list.
        let mut chosen = list;
        for pocs in &refs.pocs {
            for &poc in pocs {
                if poc > refs.poc { chosen = 1-h.col_list; break; }
            }
        }
        chosen
    };
    let (idx,dx,dy) = pair[l];
    if idx < 0 { return None; }
    let from = *col.pocs[l].get(idx as usize)?;
    scale((dx,dy), col.poc as i64-from as i64, refs.poc as i64-target as i64)
}

impl Field {
    pub fn new(width: usize, height: usize, ctb: usize) -> Field {
        let mut cells = Vec::new();
        if width <= 4096 && height <= 2176 && (width|height)&3 == 0 && ctb >= 4 && ctb <= 6 {
            cells.resize(width*height/16,(0,0,0,0,0,0));
        }
        Field { width, height, ctb, origin: 0, cells }
    }

    fn absolute(&self, pu: Rect) -> Rect {
        (pu.0,pu.1+self.origin,pu.2,pu.3)
    }

    fn valid(&self, pu: Rect) -> bool {
        let (x,y,w,h) = pu;
        !self.cells.is_empty() && (x|y|w|h)&3 == 0 && w != 0 && h != 0
            && x < self.width && y < self.height && w <= self.width-x && h <= self.height-y
    }

    pub fn pair(&self, x: usize, y: usize) -> Pair {
        if x >= self.width || y >= self.height || self.cells.is_empty() { return EMPTY; }
        let v = self.cells[(y/4)*(self.width/4)+x/4];
        [((v.4&127) as i32-1,v.0 as i32,v.1 as i32),
         ((v.5&127) as i32-1,v.2 as i32,v.3 as i32)]
    }

    pub fn edge(&self, x: usize, y: usize, vertical: bool) -> bool {
        if x >= self.width || y >= self.height || self.cells.is_empty() { return false; }
        let v = self.cells[(y/4)*(self.width/4)+x/4];
        if vertical { x%4 == 0 && v.4&128 != 0 } else { y%4 == 0 && v.5&128 != 0 }
    }

    pub fn put(&mut self, pu: Rect, pair: Pair) -> Option<()> {
        if !self.valid(pu) || (pair[0].0 < 0 && pair[1].0 < 0) { return None; }
        for (idx,dx,dy) in pair {
            if idx < -1 || idx >= 15 || dx < -32768 || dx > 32767 || dy < -32768 || dy > 32767
                || (idx < 0 && (dx != 0 || dy != 0)) { return None; }
        }
        let (x,y,w,h) = pu;
        let [a,b] = pair;
        for j in 0..h/4 {
            let at = (y/4+j)*(self.width/4)+x/4;
            for i in 0..w/4 {
                self.cells[at+i] = (a.1 as i16,a.2 as i16,b.1 as i16,b.2 as i16,
                    (a.0+1) as u8 | ((i==0) as u8)<<7, (b.0+1) as u8 | ((j==0) as u8)<<7);
            }
        }
        Some(())
    }

    // Return A1, B1, B0, A0, B2. Intra regions and future partitions are
    // both still EMPTY; put() runs only after the current PU's two lists.
    fn neighbors(&self, pu: Rect, header: &Header) -> [Pair;5] {
        let (x,y,w,h) = pu;
        // Independent slices start on CTU rows. Keep pair() unrestricted
        // for deblocking across slices and collocated temporal prediction.
        let top = header.top;
        [if x == 0 { EMPTY } else { self.pair(x-1,y+h-1) },
         if y <= top { EMPTY } else { self.pair(x+w-1,y-1) },
         if y <= top { EMPTY } else { self.pair(x+w,y-1) },
         if x == 0 { EMPTY } else { self.pair(x-1,y+h) },
         if x == 0 || y <= top { EMPTY } else { self.pair(x-1,y-1) }]
    }

    pub fn amvp(&self, pu: Rect, list: usize, ref_idx: usize, index: usize,
                h: &Header, dpb: &Dpb, refs: &Refs) -> Option<Vector> {
        if !self.valid(pu) || list > h.b_slice as usize || index > 1 { return None; }
        let target = *refs.pocs[list].get(ref_idx)?;
        let [a1,b1,b0,a0,b2] = self.neighbors(pu,h);
        let left = [a0,a1];
        let above = [b0,b1,b2];
        let mut a = spatial(&left,list,target,refs,false);
        let mut b = spatial(&above,list,target,refs,false);
        if a0 == EMPTY && a1 == EMPTY {
            // With neither left neighbor, both predictors may come from
            // above: first the exact match, then the first scalable one.
            a = b;
            b = spatial(&above,list,target,refs,true);
        } else if a.is_none() { a = spatial(&left,list,target,refs,true); }
        let mut count = 0;
        if let Some(v) = a {
            if index == 0 { return Some(v); }
            count += 1;
        }
        if b != a {
            if let Some(v) = b {
                if index == count { return Some(v); }
                count += 1;
            }
        }
        if count == index {
            if let Some(v) = temporal(self.absolute(pu),list,target,h,dpb,refs) { return Some(v); }
        }
        Some((0,0))
    }

    pub fn merge(&self, pu: Rect, index: usize, omit_left: bool, omit_top: bool,
                 h: &Header, dpb: &Dpb, refs: &Refs) -> Option<Pair> {
        if !self.valid(pu) || index >= h.merge || h.merge > 5 { return None; }
        let count_lists = 1+h.b_slice as usize;
        for l in 0..count_lists { if refs.pocs[l].is_empty() { return None; } }
        let [mut a1,mut b1,b0,a0,b2] = self.neighbors(pu,h);
        if omit_left { a1 = EMPTY; }
        if omit_top { b1 = EMPTY; }
        let mut candidates = [EMPTY;5];
        let mut count = 0;
        // Duplicate tests use the original neighboring PUs, not only those
        // that survived the preceding tests. At most four spatial entries.
        for v in [a1, if b1 == a1 { EMPTY } else { b1 }, if b0 == b1 { EMPTY } else { b0 },
                  if a0 == a1 { EMPTY } else { a0 }, if b2 == a1 || b2 == b1 { EMPTY } else { b2 }] {
            if v != EMPTY {
                candidates[count] = v;
                count += 1;
                if count == 4 || count > index { break; }
            }
        }
        if count <= index && h.tmvp {
            let mut pair = EMPTY;
            for l in 0..count_lists {
                if let Some((dx,dy)) = temporal(self.absolute(pu),l,refs.pocs[l][0],h,dpb,refs) {
                    pair[l] = (0,dx,dy);
                }
            }
            if pair != EMPTY { candidates[count] = pair; count += 1; }
        }
        if h.b_slice && count > 1 && count <= index {
            // Table 8-7. Only original candidates participate in combinations.
            let original = count;
            for (i,j) in [(0,1),(1,0),(0,2),(2,0),(1,2),(2,1),(0,3),(3,0),(1,3),(3,1),(2,3),(3,2)] {
                if i >= original || j >= original { break; }
                let a = candidates[i][0];
                let b = candidates[j][1];
                if a.0 < 0 || b.0 < 0 { continue; }
                let pa = *refs.pocs[0].get(a.0 as usize)?;
                let pb = *refs.pocs[1].get(b.0 as usize)?;
                if pa == pb && a.1 == b.1 && a.2 == b.2 { continue; }
                candidates[count] = [a,b];
                count += 1;
                if count > index { break; }
            }
        }
        let mut result = candidates[index];
        if count <= index {
            let mut n = refs.pocs[0].len();
            if h.b_slice { n = n.min(refs.pocs[1].len()); }
            let id = if index-count < n { (index-count) as i32 } else { 0 };
            result[0] = (id,0,0);
            if h.b_slice { result[1] = result[0]; }
        }
        if pu.2+pu.3 == 12 && result[0].0 >= 0 { result[1] = OFF; }
        Some(result)
    }
}
