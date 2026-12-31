// H.264 §§8.2.1, 8.2.4, 8.2.5, 8.4.2.3: progressive short-term pictures.
// No index in a slice header outlives the decoding of that picture. Motion
// fields instead use a stable picture id, independent of DPB compaction.
use crate::bits::Bits;
use crate::inter::Motion;

pub struct Picture {
    pub id: i32,
    pub pixels: Vec<u8>,
    pub poc: i32,
    pub motion: Motion,
    frame_num: usize,
}

pub struct Dpb {
    pub refs: Vec<Picture>,
    next_id: i32,
    prev_msb: i64,
    prev_lsb: i64,
    prev_num: usize,
    frame_offset: i64,
}

pub struct Header {
    pub slice: usize, // 0 P, 1 B, 2 I
    pub poc: i32,
    pub spatial: bool,
    pub lists: [Vec<usize>; 2],
    explicit: bool,
    implicit: bool,
    denom: [usize; 3],
    weights: [[[(i32, i32); 3]; 32]; 2],
    blend: [[i32; 32]; 32],
    retained: bool,
    frame_num: usize,
    capacity: usize,
    remove: [bool; 16],
    reset: bool,
    idr: bool,
    discard_prior: bool,
    bottom_delta: i32,
    top: i32,
    msb: i64,
    lsb: i64,
    frame_offset: i64,
}

// FrameNumWrap equals PicNum for frame pictures.
fn pic_num(num: usize, curr: usize, modulo: usize) -> i32 {
    if num > curr { num as i32 - modulo as i32 } else { num as i32 }
}

fn before(a: &Picture, b: &Picture, list: usize, h: &Header, modulo: usize) -> bool {
    if h.slice == 0 {
        return pic_num(a.frame_num, h.frame_num, modulo) > pic_num(b.frame_num, h.frame_num, modulo);
    }
    let past = a.poc < h.poc;
    if past != (b.poc < h.poc) { return past == (list == 0); }
    if past { a.poc > b.poc } else { a.poc < b.poc }
}

fn defaults(refs: &[Picture], list: usize, h: &Header, modulo: usize) -> Vec<usize> {
    // At most 16 entries. B lists partition on POC, with past descending
    // and future ascending, and differ only in the order of the two groups.
    let mut order = Vec::new();
    for i in 0..refs.len() {
        order.push(i);
        let mut j = i;
        while j != 0 && before(&refs[i], &refs[order[j-1]], list, h, modulo) {
            order[j] = order[j-1];
            j -= 1;
        }
        order[j] = i;
    }
    order
}

fn reorder(bits: &mut Bits<'_>, refs: &[Picture], list: &mut Vec<usize>,
           active: usize, curr: usize, modulo: usize) -> Option<()> {
    // A modified prefix may deliberately contain duplicate references with
    // different weights. Remove the selected picture only from the suffix.
    if bits.bit()? {
        let mut pred = curr;
        let mut used = 0;
        loop {
            let idc = bits.ue()?;
            if idc == 3 { break; }
            if idc > 1 || used >= active { return None; }
            let delta = bits.ue()? + 1;
            if delta > modulo { return None; }
            pred = if idc == 0 { (pred + modulo - delta) % modulo } else { (pred + delta) % modulo };
            let mut chosen = 0;
            while chosen < refs.len() && refs[chosen].frame_num != pred { chosen += 1; }
            if chosen == refs.len() { return None; }
            let mut updated = Vec::new();
            for &i in &list[..used] { updated.push(i); }
            updated.push(chosen);
            for &i in &list[used..] {
                if i != chosen && updated.len() < active { updated.push(i); }
            }
            *list = updated;
            used += 1;
        }
    }
    while list.len() > active { list.pop(); }
    if list.len() != active { return None; }
    Some(())
}

fn weight(bits: &mut Bits<'_>) -> Option<(i32, i32)> {
    let w = bits.se()?;
    let o = bits.se()?;
    if w < -128 || w > 127 || o < -128 || o > 127 { return None; }
    Some((w, o))
}

fn implicit_weight(now: i32, a: i32, b: i32) -> i32 {
    let td = (b - a).max(-128).min(127);
    if td == 0 { return 32; }
    let tb = (now - a).max(-128).min(127);
    let tx = (16384 + (td / 2).abs()) / td;
    let scale = ((tb * tx + 32) >> 6).max(-1024).min(1023);
    let w = scale >> 2;
    if w < -64 || w > 128 { 32 } else { w }
}

impl Header {
    // A picture has one reference marking and one POC. Prediction lists,
    // direct mode and weights, on the other hand, may vary across slices.
    pub fn same_picture(&self, other: &Header) -> bool {
        self.slice == other.slice && self.frame_num == other.frame_num
            && self.idr == other.idr && self.retained == other.retained
            && self.lsb == other.lsb && self.bottom_delta == other.bottom_delta
            && self.discard_prior == other.discard_prior && self.reset == other.reset
            && self.remove == other.remove
    }

    fn read_weights(&mut self, bits: &mut Bits<'_>) -> Option<()> {
        let y = bits.ue()?;
        let uv = bits.ue()?;
        if y > 7 || uv > 7 { return None; }
        self.denom = [y, uv, uv];
        for l in 0..2 {
            for r in 0..self.lists[l].len() {
                let lum = if bits.bit()? { weight(bits)? } else { (1 << y, 0) };
                let mut values = [lum, (1 << uv, 0), (1 << uv, 0)];
                if bits.bit()? {
                    values[1] = weight(bits)?;
                    values[2] = weight(bits)?;
                }
                self.weights[l][r] = values;
            }
        }
        Some(())
    }

    // r0/r1 are slice-list indices (-1 if unused). Rounding is performed once
    // for a bi-predicted pixel, not by weighting each list independently.
    pub fn combine(&self, plane: usize, r0: i8, r1: i8, samples: &[(&[u8],usize);2],
                   output: &mut [u8], start: usize, stride: usize, w: usize, h: usize) {
        // Resolve weights once per partition. The default bi-prediction
        // and implicit weight 32 both reduce to a rounded byte average.
        let (wa, wb, shift, offset) = if r0 >= 0 && r1 >= 0 {
            if self.explicit {
                let (a, u) = self.weights[0][r0 as usize][plane];
                let (b, v) = self.weights[1][r1 as usize][plane];
                (a, b, self.denom[plane]+1, (u+v+1) >> 1)
            } else if self.implicit {
                let b = self.blend[r0 as usize][r1 as usize];
                (64-b, b, 6, 0)
            } else { (1, 1, 1, 0) }
        } else if r0 >= 0 || r1 >= 0 {
            let (list, index) = if r0 >= 0 { (0, r0) } else { (1, r1) };
            let (a, u) = if self.explicit { self.weights[list][index as usize][plane] }
                         else { (1, 0) };
            let d = if self.explicit { self.denom[plane] } else { 0 };
            if list == 0 { (a, 0, d, u) } else { (0, a, d, u) }
        } else { (0, 0, 0, 0) };
        let unit = 1i32 << shift;
        let round = unit >> 1;
        if offset == 0 && ((wa == unit && wb == 0) || (wb == unit && wa == 0)) {
            let (src,step) = samples[(wb == unit) as usize];
            for j in 0..h {
                let to = start+j*stride;
                output[to..to+w].copy_from_slice(&src[j*step..j*step+w]);
            }
            return;
        }
        #[cfg(feature = "simd")]
        let average = offset == 0 && wa == wb && wa*2 == unit;
        let [(left,sa),(right,sb)] = *samples;
        for j in 0..h {
            let to = start+j*stride;
            let row = &mut output[to..to+w];
            let a = &left[j*sa..j*sa+w];
            let b = &right[j*sb..j*sb+w];
            let mut i = 0;
            #[cfg(feature = "simd")]
            while i+8 <= w {
                use std::simd::prelude::*;
                let u = u8x8::from_slice(&a[i..]);
                let v = u8x8::from_slice(&b[i..]);
                if average {
                    let sum = u.cast::<u16>()+v.cast::<u16>()+u16x8::splat(1);
                    (sum >> u16x8::splat(1)).cast::<u8>().copy_to_slice(&mut row[i..]);
                } else {
                    let sum = u.cast::<i32>()*i32x8::splat(wa) + v.cast::<i32>()*i32x8::splat(wb);
                    let value = ((sum+i32x8::splat(round)) >> i32x8::splat(shift as i32))
                        + i32x8::splat(offset);
                    let clipped = value.simd_max(i32x8::splat(0)).simd_min(i32x8::splat(255));
                    clipped.cast::<u8>().copy_to_slice(&mut row[i..]);
                }
                i += 8;
            }
            while i < w {
                let sum = wa*a[i] as i32 + wb*b[i] as i32 + round;
                row[i] = ((sum >> shift) + offset).max(0).min(255) as u8;
                i += 1;
            }
        }
    }

    fn marking(&mut self, b: &mut Bits<'_>, refs: &[Picture], modulo: usize) -> Option<()> {
        if !b.bit()? {
            // Sliding window: discard the short-term picture with smallest PicNum.
            if refs.len() >= self.capacity && !refs.is_empty() {
                let mut victim = 0;
                for i in 1..refs.len() {
                    if pic_num(refs[i].frame_num, self.frame_num, modulo)
                        < pic_num(refs[victim].frame_num, self.frame_num, modulo) { victim = i; }
                }
                self.remove[victim] = true;
            }
            return Some(());
        }
        let mut cleared = false;
        for _ in 0..19 {
            let op = b.ue()?;
            if op == 0 { return Some(()); }
            if self.reset { return None; }
            if op == 1 {
                let difference = b.ue()? + 1;
                if difference > modulo { return None; }
                let target = self.frame_num as i32 - difference as i32;
                let mut i = 0;
                while i < refs.len() && pic_num(refs[i].frame_num, self.frame_num, modulo) != target { i += 1; }
                if i == refs.len() || self.remove[i] { return None; }
                self.remove[i] = true;
            } else if op == 4 && !cleared && b.ue()? == 0 {
                cleared = true; // no long-term pictures are present
            } else if op == 5 {
                self.reset = true;
            } else { return None; }
        }
        None
    }
}

impl Dpb {
    pub fn new() -> Dpb {
        Dpb { refs: Vec::new(), next_id: 0, prev_msb: 0, prev_lsb: 0, prev_num: 0, frame_offset: 0 }
    }

    // Parse everything after idr_pic_id through dec_ref_pic_marking. Do not
    // evict any picture while this slice may still need it for prediction.
    pub fn header(&self, b: &mut Bits<'_>, slice: usize, idr: bool, retained: bool,
                  frame_num: usize, frame_bits: usize, poc_bits: usize, bottom_poc: bool,
                  max_refs: usize, l0: usize, l1: usize, weighted: bool, bipred: usize) -> Option<Header> {
        if slice > 2 || frame_bits < 4 || frame_bits > 16 || frame_num >= (1usize << frame_bits)
            || (poc_bits != 0 && (poc_bits < 4 || poc_bits > 16)) || max_refs > 16 || bipred > 2
            || (idr && (slice != 2 || frame_num != 0 || !retained)) { return None; }
        let modulo = 1usize << frame_bits;
        let mut frame_offset = if idr { 0 } else { self.frame_offset };
        if !idr && frame_num < self.prev_num { frame_offset += modulo as i64; }
        let mut msb = 0i64;
        let mut lsb = 0i64;
        let mut bottom_delta = 0;
        let top;
        let poc;
        if poc_bits != 0 {
            let span = 1i64 << poc_bits;
            lsb = b.take(poc_bits)? as i64;
            let prev = if idr { 0 } else { self.prev_lsb };
            msb = if idr { 0 } else { self.prev_msb };
            if prev - lsb >= span/2 { msb += span; }
            else if lsb - prev > span/2 { msb -= span; }
            top = msb + lsb;
            if bottom_poc { bottom_delta = b.se()?; }
            poc = top.min(top + bottom_delta as i64);
        } else {
            top = 2*(frame_offset + frame_num as i64) - (!retained) as i64;
            poc = top;
        }
        // Preserve room for motion scaling's signed POC differences.
        if poc < -1000000000 || top > 1000000000 { return None; }
        let mut h = Header { slice, poc: poc as i32, spatial: false, lists: [Vec::new(), Vec::new()],
            explicit: (slice == 0 && weighted) || (slice == 1 && bipred == 1),
            implicit: slice == 1 && bipred == 2, denom: [0; 3],
            weights: [[[(0,0); 3]; 32]; 2], blend: [[32; 32]; 32], retained, frame_num,
            capacity: max_refs.max(1), remove: [false; 16], reset: false, top: top as i32,
            idr, discard_prior: false, bottom_delta, msb, lsb, frame_offset };
        if slice == 1 { h.spatial = b.bit()?; }
        if slice != 2 {
            let mut active = [l0, l1];
            if b.bit()? {
                active[0] = b.ue()? + 1;
                if slice == 1 { active[1] = b.ue()? + 1; }
            }
            let count = if slice == 1 { 2 } else { 1 };
            for l in 0..count {
                if active[l] == 0 || active[l] > 32 { return None; }
                h.lists[l] = defaults(&self.refs, l, &h, modulo);
            }
            if slice == 1 && self.refs.len() > 1 && h.lists[0] == h.lists[1] {
                let a = h.lists[1][0];
                h.lists[1][0] = h.lists[1][1];
                h.lists[1][1] = a;
            }
            for l in 0..count {
                reorder(b, &self.refs, &mut h.lists[l], active[l], frame_num, modulo)?;
            }
            if h.explicit { h.read_weights(b)?; }
            if h.implicit {
                for i in 0..h.lists[0].len() {
                    for j in 0..h.lists[1].len() {
                        h.blend[i][j] = implicit_weight(h.poc, self.refs[h.lists[0][i]].poc,
                                                      self.refs[h.lists[1][j]].poc);
                    }
                }
            }
        }
        if idr {
            h.discard_prior = b.bit()?; // MP4 controls output order
            if b.bit()? { return None; } // long_term_reference_flag
        } else if retained {
            h.marking(b, &self.refs, modulo)?;
        }
        Some(h)
    }

    pub fn store(&mut self, h: Header, pixels: Vec<u8>, motion: Motion) -> Option<()> {
        // Commit the IDR reset only after every slice decoded successfully.
        if h.idr { self.refs.clear(); }
        self.prev_num = if h.reset { 0 } else { h.frame_num };
        self.frame_offset = if h.reset { 0 } else { h.frame_offset };
        if !h.retained { return Some(()); }
        let mut i = self.refs.len();
        while i != 0 {
            i -= 1;
            if h.reset || h.remove[i] { self.refs.remove(i); }
        }
        if self.refs.len() >= h.capacity || self.next_id == i32::MAX { return None; }
        for r in &self.refs {
            if r.frame_num == self.prev_num { return None; }
        }
        self.prev_msb = if h.reset { 0 } else { h.msb };
        self.prev_lsb = if h.reset { h.top as i64 - h.poc as i64 } else { h.lsb };
        let poc = if h.reset { 0 } else { h.poc };
        self.refs.push(Picture { id: self.next_id, pixels, poc, motion, frame_num: self.prev_num });
        self.next_id += 1;
        Some(())
    }
}
