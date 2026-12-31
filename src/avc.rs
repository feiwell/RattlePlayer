// Progressive 8-bit 4:2:0, raster-ordered slices. Keep decoded reference
// pictures at coded dimensions; crop only the copies sent to the renderer.
use crate::bits::Bits;
use crate::deblock::{Edges, SliceFilter};
use crate::inter::Motion;
use crate::dpb::{Dpb, Header};
use crate::syntax::Syntax;
use crate::{cavlc, high, intra};

// H.264 table 9-4, coded_block_pattern for ChromaArrayType 1.
const INTRA_CBP: [usize; 48] = [
    47,31,15,0,23,27,29,30,7,11,13,14,39,43,45,46,
    16,3,5,10,12,19,21,26,28,35,37,42,44,1,2,4,
    8,17,18,20,24,6,9,22,25,32,33,34,36,40,38,41,
];
const INTER_CBP: [usize; 48] = [
    0,16,1,2,4,8,32,3,5,10,12,15,47,7,11,13,
    14,6,9,31,35,37,42,44,33,34,36,40,39,43,45,46,
    17,18,20,24,19,21,26,28,23,27,29,30,22,25,38,41,
];
// luma4x4BlkIdx -> raster index within a 16x16 macroblock.
const SCAN: [usize; 16] = [0,1,4,5,2,3,6,7,8,9,12,13,10,11,14,15];
const ZIG4: [usize; 16] = [0,1,4,8,5,2,3,6,9,12,13,10,7,11,14,15];
const ZIG8: [usize; 64] = [
    0,1,8,16,9,2,3,10,17,24,32,25,18,11,4,5,
    12,19,26,33,40,48,41,34,27,20,13,6,7,14,21,28,
    35,42,49,56,57,50,43,36,29,22,15,23,30,37,44,51,
    58,59,52,45,38,31,39,46,53,60,61,54,47,55,62,63,
];

fn chroma_qp(qp: usize, offset: i32) -> usize {
    let q = (qp as i32 + offset).max(0).min(51) as usize;
    if q < 30 { q } else {
        [29usize,30,31,32,32,33,34,34,35,35,36,36,37,37,37,38,38,38,39,39,39,39][q-30]
    }
}

fn rbsp(nal: &[u8]) -> Option<Vec<u8>> {
    let mut data = Vec::with_capacity(nal.len());
    let mut zeros = 0;
    for i in 1..nal.len() {
        let byte = nal[i];
        if zeros == 2 {
            if byte <= 2 { return None; }
            if byte == 3 {
                if i+1 == nal.len() || nal[i+1] > 3 { return None; }
                zeros = 0;
                continue;
            }
        }
        zeros = if byte == 0 { zeros+1 } else { 0 };
        data.push(byte);
    }
    Some(data)
}

fn trailing(b: &mut Bits<'_>) -> Option<()> {
    if b.left() > 8 || !b.bit()? { return None; }
    let rest = b.left();
    if b.take(rest)? != 0 { return None; }
    Some(())
}

fn hrd(b: &mut Bits<'_>) -> Option<()> {
    let n = b.ue()?;
    if n > 31 { return None; }
    b.take(8)?;
    for _ in 0..n+1 {
        b.ue()?;
        b.ue()?;
        b.bit()?;
    }
    b.take(20)?;
    Some(())
}

fn vui(b: &mut Bits<'_>) -> Option<crate::video_color::Prefix> {
    let prefix = crate::video_color::vui_prefix(b)?;
    if b.bit()? { b.ue()?; b.ue()?; }
    if b.bit()? { b.take(32)?; b.take(32)?; b.bit()?; }
    let nal = b.bit()?;
    if nal { hrd(b)?; }
    let vcl = b.bit()?;
    if vcl { hrd(b)?; }
    if nal || vcl { b.bit()?; }
    b.bit()?;
    if b.bit()? {
        b.bit()?;
        for _ in 0..6 { b.ue()?; }
    }
    Some(prefix)
}

struct Params {
    prefix: crate::video_color::Prefix,
    cols: usize,
    rows: usize,
    x: usize,
    y: usize,
    frame_bits: usize,
    poc_bits: usize,
    pps_id: usize,
    bottom_poc: bool,
    filter_control: bool,
    initial_qp: i32,
    chroma_offset: i32,
    max_refs: usize,
    l0: usize,
    l1: usize,
    weighted: bool,
    bipred: usize,
    cabac: bool,
    direct8: bool,
    transform8: bool,
    high: bool,
}

fn params(sps: &[u8], pps: &[u8], width: usize, height: usize) -> Option<Params> {
    let data = rbsp(sps)?;
    let mut b = Bits::new(&data);
    let profile = b.take(8)?;
    if (profile != 66 && profile != 77 && profile != 100) || b.take(8)? & 3 != 0 { return None; }
    b.take(8)?; // level_idc
    let sps_id = b.ue()?;
    // Only default flat scaling matrices, no transform bypass or high bit depth.
    if profile == 100 && (b.ue()? != 1 || b.ue()? != 0 || b.ue()? != 0 || b.bit()? || b.bit()?) {
        return None;
    }
    let frame_bits = b.ue()? + 4;
    let poc_bits = match b.ue()? {
        0 => b.ue()? + 4,
        2 => 0,
        _ => return None,
    };
    let max_refs = b.ue()?;
    if sps_id > 31 || frame_bits > 16 || poc_bits > 16 || max_refs > 16 || b.bit()? { return None; }
    let cols = b.ue()? + 1;
    let rows = b.ue()? + 1;
    if cols > 256 || rows > 135 || !b.bit()? { return None; }
    let direct8 = b.bit()?;
    // Bound decoded pictures plus per-4x4-block context for each reference.
    if cols * rows * (max_refs + 1) > 350000 { return None; }
    let (mut x, mut y) = (0usize, 0usize);
    let (mut right, mut bottom) = (0usize, 0usize);
    if b.bit()? {
        x = 2 * b.ue()?;
        right = 2 * b.ue()?;
        y = 2 * b.ue()?;
        bottom = 2 * b.ue()?;
    }
    if width == 0 || height == 0 || width > 4096 || height > 2160
        || x + width + right != cols * 16 || y + height + bottom != rows * 16 { return None; }
    let prefix = if b.bit()? { vui(&mut b)? } else { ([None; 4], (0, 0, 0)) };
    trailing(&mut b)?;

    let pic = rbsp(pps)?;
    let mut p = Bits::new(&pic);
    let pps_id = p.ue()?;
    if pps_id > 255 || p.ue()? != sps_id { return None; }
    let cabac = p.bit()?;
    if profile == 66 && cabac { return None; }
    let bottom_poc = p.bit()?;
    if p.ue()? != 0 { return None; } // no FMO
    let l0 = p.ue()? + 1;
    let l1 = p.ue()? + 1;
    let weighted = p.bit()?;
    let bipred = p.take(2)?;
    if l0 > 16 || l1 > 16 || bipred > 2 { return None; }
    let delta = p.se()?;
    let qs = p.se()?;
    let chroma_offset = p.se()?;
    let filter_control = p.bit()?;
    if delta < -26 || delta > 25 || qs < -26 || qs > 25 || chroma_offset < -12 || chroma_offset > 12
        || p.bit()? || p.bit()? { return None; }
    let mut transform8 = false;
    if profile == 100 {
        let mut test = Bits::new(&pic);
        test.pos = p.pos;
        if trailing(&mut test).is_none() {
            transform8 = p.bit()?;
            if p.bit()? || p.se()? != chroma_offset { return None; }
        }
    }
    trailing(&mut p)?;
    Some(Params { prefix, cols, rows, x, y, frame_bits, poc_bits, pps_id, bottom_poc, filter_control,
                  initial_qp: delta + 26, chroma_offset, max_refs, l0, l1, weighted, bipred,
                  cabac, direct8, transform8, high: profile == 100 })
}

// Keep entropy contexts in raster order. Zero-initialization accounts for
// skipped and uncoded blocks; PCM contributes 16 even in the chroma planes.
struct Context {
    stride: usize,
    first: usize,
    high: bool,
    counts: Vec<u8>,
    modes: Vec<u8>,
}

impl Context {
    fn new(p: &Params, rows: usize) -> Context {
        let area = p.cols * rows * 16;
        let mut counts = Vec::new();
        let mut modes = Vec::new();
        counts.resize(area + area/2, 0u8);
        modes.resize(area, 2u8);
        Context { stride: p.cols * 4, first: 0, high: p.high, counts, modes }
    }

    fn index(&self, plane: usize, x: usize, y: usize) -> usize {
        let area = self.modes.len();
        if plane == 0 { y*self.stride + x }
        else { area + (plane-1)*(area/4) + y*(self.stride/2) + x }
    }

    // Coordinates are in 4x4 blocks. Only external neighbors can cross
    // the slice boundary, even for a mid-row start.
    fn neighbors(&self, plane: usize, x: usize, y: usize) -> (bool, bool) {
        if self.first == 0 { return (x != 0, y != 0); }
        let side = if plane == 0 { 4 } else { 2 };
        let cols = self.stride/4;
        let mb = (y/side)*cols + x/side;
        (x != 0 && (x%side != 0 || mb > self.first),
         y != 0 && (y%side != 0 || mb >= self.first+cols))
    }

    fn nc(&self, plane: usize, x: usize, y: usize) -> i32 {
        let (left, top) = self.neighbors(plane,x,y);
        let mut sum = 0i32;
        if left { sum += self.counts[self.index(plane,x-1,y)] as i32; }
        if top { sum += self.counts[self.index(plane,x,y-1)] as i32; }
        if left && top { (sum + 1) / 2 } else { sum }
    }

    fn modes(&mut self, b: &mut Bits<'_>, entropy: &mut Option<Syntax>, bx: usize, by: usize,
             large: bool) -> Option<()> {
        let side = if large { 2 } else { 1 };
        for j in 0..(16/(side*side)) {
            let r = SCAN[j*side*side];
            let x = bx + r%4;
            let y = by + r/4;
            let i = y*self.stride + x;
            let (left, top) = self.neighbors(0,x,y);
            let pred = if !left || !top { 2 } else {
                self.modes[i-1].min(self.modes[i-self.stride])
            };
            let rem = if let Some(c) = entropy { c.mode(b)? } else if b.bit()? { 8 } else { b.take(3)? };
            let mode = if rem == 8 { pred } else { rem as u8 + (rem >= pred as usize) as u8 };
            for dy in 0..side {
                for dx in 0..side { self.modes[i + dy*self.stride + dx] = mode; }
            }
        }
        Some(())
    }

    fn pcm(&mut self, b: &mut Bits<'_>, out: &mut [u8], mx: usize, my: usize) -> Option<()> {
        let align = (8 - b.pos%8)%8;
        if b.take(align)? != 0 { return None; }
        for plane in 0..3 {
            let side = if plane == 0 { 16 } else { 8 };
            let stride = self.stride * (side/4);
            let base = self.index(plane, mx*(side/4), my*(side/4));
            let start = self.index(plane, 0, 0)*16 + my * side * stride + mx*side;
            for y in 0..side {
                for x in 0..side {
                    out[start + y*stride + x] = b.take(8)? as u8;
                }
            }
            for y in 0..side/4 {
                for x in 0..side/4 { self.counts[base + y*(stride/4) + x] = 16; }
            }
        }
        Some(())
    }

    fn block(&self, b: &mut Bits<'_>, entropy: &mut Option<Syntax>, cat: usize,
             plane: usize, x: usize, y: usize) -> Option<([i32;16],usize)> {
        if let Some(c) = entropy {
            let (values, count) = c.block(b, cat, plane, x, y)?;
            let mut coeff = [0i32;16];
            coeff.copy_from_slice(&values[..16]);
            return Some((coeff, count));
        }
        if cat == 3 { return cavlc::block(b, -1, 4, self.high); }
        let max = if cat == 1 || cat == 4 { 15 } else { 16 };
        cavlc::block(b, self.nc(plane,x,y), max, self.high)
    }

    fn large_luma(&mut self, b: &mut Bits<'_>, entropy: &mut Option<Syntax>, out: &mut [u8],
                  bx: usize, by: usize, predict: bool, cbp: usize, qp: usize) -> Option<()> {
        for group in 0..4 {
            let x = bx + (group%2)*2;
            let y = by + (group/2)*2;
            let base = y*self.stride + x;
            if predict {
                let tr = group != 3 && x + 2 < self.stride;
                high::pred8(out, self.stride*4, x*4, y*4, self.modes[base] as usize, tr, self.first)?;
            }
            if cbp & (1 << group) == 0 { continue; }
            let mut coeff = [0i32;64];
            if let Some(c) = entropy {
                let (values, count) = c.block(b, 5, 0, x, y)?;
                coeff = values;
                for k in 0..4 { self.counts[base+k%2+k/2*self.stride] = count as u8; }
            } else {
                // Four interleaved CAVLC lists. Preserve each nC for the next
                // entropy context, not the nonzero status of the entire 8x8.
                for k in 0..4 {
                    let (part, count) = cavlc::block(b, self.nc(0,x+k%2,y+k/2), 16, self.high)?;
                    self.counts[base+k%2+k/2*self.stride] = count as u8;
                    for i in 0..16 { coeff[ZIG8[4*i+k]] = part[ZIG4[i]]; }
                }
            }
            high::residual(out, self.stride*4, x*4, y*4, qp, &coeff)?;
        }
        Some(())
    }

    fn prepare_filter(&mut self, edges: &[Edges]) {
        for mb in 0..edges.len() {
            match edges[mb] { Edges::Transform8 => (), _ => continue }
            let x = (mb % (self.stride/4))*4;
            let y = (mb / (self.stride/4))*4;
            for g in 0..4 {
                let a = (y + 2*(g/2))*self.stride + x + 2*(g%2);
                let count = self.counts[a] | self.counts[a+1] | self.counts[a+self.stride] | self.counts[a+self.stride+1];
                for k in 0..4 { self.counts[a + k%2 + k/2*self.stride] = count; }
            }
        }
    }

    fn residuals(&mut self, b: &mut Bits<'_>, entropy: &mut Option<Syntax>, out: &mut [u8], mb: usize, kind: usize,
                 cbp: usize, qp: usize, qpc: usize, large: bool) -> Option<()> {
        let bx = (mb % (self.stride / 4)) * 4;
        let by = (mb / (self.stride / 4)) * 4;
        let stride = self.stride*4;
        // kind 0 = I4x4, 1..24 = I16x16, 26 = inter.
        let i16x16 = kind > 0 && kind <= 24;
        let mut dc = [0i32;16];
        if i16x16 {
            let (coeff, _) = self.block(b, entropy, 0, 0, bx, by)?;
            dc = intra::luma_dc(&coeff, qp)?;
        }
        if large { self.large_luma(b, entropy, out, bx, by, kind == 0, cbp, qp)?; }
        let blocks = if large || (kind == 26 && cbp & 15 == 0) { 0 } else { 16 };
        for i in 0..blocks {
            if kind == 26 && cbp & (1 << (i/4)) == 0 { continue; }
            let r = SCAN[i];
            let x = bx + r%4;
            let y = by + r/4;
            let index = self.index(0,x,y);
            if kind == 0 {
                let tr = i != 3 && i != 7 && i != 11 && i != 13 && i != 15 && x+1 < self.stride;
                intra::pred4(out, stride, x*4, y*4, self.modes[index] as usize, tr, self.first)?;
            }
            let mut coeff = [0i32; 16];
            if cbp & (1 << (i/4)) != 0 {
                let (values, count) = self.block(b, entropy, if i16x16 { 1 } else { 2 }, 0, x, y)?;
                self.counts[index] = count as u8;
                coeff = values;
            }
            if self.counts[index] > 0 || dc[r] != 0 {
                let override_dc = if i16x16 { Some(dc[r]) } else { None };
                intra::residual(out, stride, x*4, y*4, qp, &coeff, override_dc)?;
            }
        }
        if cbp < 16 { return Some(()); }
        let mut chroma = [[0i32;4];2];
        for c in 0..2 {
            let (coeff, _) = self.block(b, entropy, 3, c+1, bx/2, by/2)?;
            chroma[c] = intra::chroma_dc(&coeff, qpc)?;
        }
        for c in 0..2 {
            let start = self.index(c+1,0,0)*16;
            for i in 0..4 {
                let x = bx/2 + i%2;
                let y = by/2 + i/2;
                let index = self.index(c+1,x,y);
                let mut coeff = [0i32;16];
                if cbp >= 32 {
                    let (values, count) = self.block(b, entropy, 4, c+1, x, y)?;
                    self.counts[index] = count as u8;
                    coeff = values;
                }
                if self.counts[index] > 0 || chroma[c][i] != 0 {
                    intra::residual(&mut out[start..], stride/2, x*4, y*4, qpc,
                                    &coeff, Some(chroma[c][i]))?;
                }
            }
        }
        Some(())
    }
}

fn use_large(b: &mut Bits<'_>, entropy: &mut Option<Syntax>, mb: usize) -> Option<bool> {
    if let Some(c) = entropy { c.transform(b, mb) } else { b.bit() }
}

struct Slice {
    nal: u8,
    data: Vec<u8>,
    first: usize,
}

// The main frame covers the whole picture. Each worker allocates only
// its own rows. Slice filters always retain full-picture addresses.
struct Frame {
    origin: usize,
    rows: usize,
    pixels: Vec<u8>,
    context: Context,
    motion: Motion,
    qps: Vec<(usize,usize)>,
    intra: Vec<bool>,
    edges: Vec<Edges>,
    filters: Vec<SliceFilter>,
    plans: Vec<Vec<crate::deblock::Boundary>>,
    header: Option<Header>,
    idr_id: usize,
}

impl Frame {
    fn new(p: &Params, origin: usize, rows: usize) -> Frame {
        let total = p.cols*rows;
        let mut pixels = Vec::new();
        pixels.resize(total*384, 0u8);
        let motion = Motion::new(p.cols, rows, origin / p.cols, p.rows);
        Frame { origin, rows, pixels, context: Context::new(p, rows), motion,
            qps: Vec::with_capacity(total), intra: Vec::with_capacity(total),
            edges: Vec::with_capacity(total), filters: Vec::new(), plans: Vec::new(), header: None, idr_id: 0 }
    }

    fn append(&mut self, other: Frame) -> Option<()> {
        let first = other.origin;
        let len = other.qps.len();
        let end = first + len;
        let total = self.pixels.len()/384;
        if first != self.qps.len() || end > total || len*384 != other.pixels.len()
            || self.idr_id != other.idr_id
            || !self.header.as_ref()?.same_picture(other.header.as_ref()?) { return None; }
        self.motion.merge_rows(&other.motion, first)?;
        self.pixels[first*256..end*256].copy_from_slice(&other.pixels[..len*256]);
        for c in 0..2 {
            let base = 256+c*64;
            let start = total*base+first*64;
            self.pixels[start..start+len*64].copy_from_slice(&other.pixels[len*base..len*(base+64)]);
        }
        // Deblocking only needs the luma counts. No later prediction can
        // consult another slice's context or its chroma counts.
        self.context.counts[first*16..end*16].copy_from_slice(&other.context.counts[..len*16]);
        self.qps.extend_from_slice(&other.qps);
        self.intra.extend_from_slice(&other.intra);
        for item in other.edges { self.edges.push(item); }
        for filter in other.filters { self.filters.push(filter); }
        for plan in other.plans { self.plans.push(plan); }
        Some(())
    }

    fn prepare_counts(&mut self, p: &Params) {
        // CABAC already stored the same count in every 4x4 cell of
        // each 8x8 transform. Only CAVLC keeps four separate nC values.
        if p.transform8 && !p.cabac { self.context.prepare_filter(&self.edges); }
    }

    fn prepare_filter(&mut self, p: &Params) -> Option<()> {
        self.prepare_counts(p);
        let s = self.filters.first()?;
        if self.filters.len() != 1 || s.first != self.origin || s.end != self.origin+self.qps.len()
            || s.end%p.cols != 0 { return None; }
        let mut plan = Vec::new();
        let end = s.end-self.origin;
        if s.mode != 1 && end > p.cols {
            // Defer the first row to the merged picture: its upper edge
            // may depend on the previous slice. All remaining horizontal
            // boundaries are inside this slice, even in mode 2.
            let local = SliceFilter { first: p.cols, end, mode: 0, alpha: s.alpha, beta: s.beta };
            plan = Vec::with_capacity(end*2);
            crate::deblock::filter(&mut self.pixels,p.cols,self.rows,&self.qps,&self.intra,
                &self.context.counts,&self.motion,&self.edges,&local,Some(&mut plan))?;
        }
        self.plans.push(plan);
        Some(())
    }

    fn deblock(&mut self, p: &Params) -> Option<()> {
        if !self.plans.is_empty() {
            if self.plans.len() != self.filters.len() { return None; }
            for i in 0..self.filters.len() {
                let s = &self.filters[i];
                let first = SliceFilter { first: s.first, end: s.first+p.cols, mode: s.mode,
                                          alpha: s.alpha, beta: s.beta };
                crate::deblock::filter(&mut self.pixels,p.cols,p.rows,&self.qps,&self.intra,
                    &self.context.counts,&self.motion,&self.edges,&first,None)?;
                crate::deblock::apply_boundaries(&mut self.pixels,p.cols,p.rows,s,&self.plans[i]);
            }
            return Some(());
        }
        self.prepare_counts(p);
        for settings in &self.filters {
            crate::deblock::filter(&mut self.pixels, p.cols, p.rows, &self.qps, &self.intra,
                &self.context.counts, &self.motion, &self.edges, settings, None)?;
        }
        Some(())
    }
}

fn slice(p: &Params, unit: &Slice, end: usize, dpb: &Dpb, frame: &mut Frame) -> Option<()> {
    let idr = unit.nal & 31 == 5;
    let retained = unit.nal & 96 != 0;
    let mut b = Bits::new(&unit.data);
    if b.ue()? != unit.first || unit.first != frame.origin + frame.qps.len()
        || unit.first >= end || end > frame.origin + p.cols*frame.rows { return None; }
    let code = b.ue()?;
    let slice_type = code % 5;
    let inter = slice_type != 2;
    if code > 9 || slice_type > 2 || (slice_type == 1 && !p.direct8) || b.ue()? != p.pps_id { return None; }
    let frame_num = b.take(p.frame_bits)?;
    let idr_id = if idr { b.ue()? } else { 0 };
    if idr && (inter || !retained || frame_num != 0 || idr_id > 65535) { return None; }
    let header = dpb.header(&mut b, slice_type, idr, retained, frame_num, p.frame_bits,
                            p.poc_bits, p.bottom_poc, p.max_refs, p.l0, p.l1, p.weighted, p.bipred)?;
    if let Some(previous) = &frame.header {
        if idr_id != frame.idr_id || !header.same_picture(previous) { return None; }
    }
    let init = if p.cabac && inter { b.ue()? } else { 0 };
    if init > 2 { return None; }
    let mut qp = p.initial_qp as i64 + b.se()? as i64;
    if qp < 0 || qp > 51 { return None; }
    let filter = if p.filter_control { b.ue()? } else { 0 };
    if filter > 2 { return None; }
    let (alpha, beta) = if p.filter_control && filter != 1 {
        let a = b.se()?;
        let z = b.se()?;
        if a < -6 || a > 6 || z < -6 || z > 6 { return None; }
        (a*2, z*2)
    } else { (0, 0) };
    frame.filters.push(SliceFilter { first: unit.first, end, mode: filter, alpha, beta });
    let first = unit.first - frame.origin;
    let end = end - frame.origin;
    let qps = &mut frame.qps;
    let intra_mb = &mut frame.intra;
    let edges = &mut frame.edges;
    let mut entropy = if p.cabac {
        Some(Syntax::new(&mut b, p.cols, frame.rows, slice_type, init, qp as usize, first, end)?)
    } else { None };
    let context = &mut frame.context;
    context.first = first;
    let motion = &mut frame.motion;
    motion.start_slice(first,dpb,&header)?;
    let out = &mut frame.pixels;
    let area = p.cols*frame.rows*256;
    let mut mb = first;
    while mb < end {
        if inter {
            let run = if let Some(c) = &mut entropy { c.skip(&mut b, mb)? as usize } else { b.ue()? };
            if run > end - mb { return None; }
            for _ in 0..run {
                motion.predict(&mut b, &mut entropy, mb, 100, dpb, &header, out)?;
                qps.push((qp as usize, chroma_qp(qp as usize, p.chroma_offset)));
                intra_mb.push(false);
                // P_Skip uses one vector. B_Skip can differ by 8x8 quadrant.
                edges.push(if slice_type == 0 { Edges::NoLuma16 } else { Edges::NoLuma8 });
                if let Some(c) = &mut entropy { c.finish(&mut b, mb, mb+1 == end)?; }
                mb += 1;
            }
            if p.cabac && run != 0 { continue; }
            if mb == end { break; }
        }
        let mb_type = if let Some(c) = &mut entropy { c.mb_type(&mut b, mb)? } else { b.ue()? };
        let base = if slice_type == 0 { 5 } else if slice_type == 1 { 23 } else { 0 };
        if mb_type > base + 25 { return None; }
        let kind = if mb_type < base { 26 } else { mb_type - base };
        let mx = mb % p.cols;
        let my = mb / p.cols;
        intra_mb.push(kind != 26);
        if kind == 25 {
            context.pcm(&mut b, out, mx, my)?;
            qps.push((0, chroma_qp(0, p.chroma_offset)));
            edges.push(Edges::All);
            if let Some(c) = &mut entropy {
                c.pcm(&mut b, mb)?;
                c.finish(&mut b, mb, mb+1 == end)?;
            }
            mb += 1;
            continue;
        }
        let mut large = false;
        let mut allow_large = false;
        if kind == 26 {
            allow_large = motion.predict(&mut b, &mut entropy, mb, mb_type, dpb, &header, out)?;
        } else {
            if kind == 0 {
                large = p.transform8 && use_large(&mut b, &mut entropy, mb)?;
                context.modes(&mut b, &mut entropy, mx*4, my*4, large)?;
            } else {
                intra::pred16(&mut out[..area], p.cols*16, mx*16, my*16, (kind-1)%4, first)?;
            }
            let mode = if let Some(c) = &mut entropy { c.chroma(&mut b, mb)? } else { b.ue()? };
            if mode > 3 { return None; }
            for c in 0..2 {
                let start = area + c * (area/4);
                intra::pred8(&mut out[start..start+area/4], p.cols*8, mx*8, my*8, mode, first)?;
            }
        }
        let cbp = if kind == 0 || kind == 26 {
            if let Some(c) = &mut entropy { c.cbp(&mut b, mb)? } else {
                let code = b.ue()?;
                if code >= 48 { return None; }
                if kind == 0 { INTRA_CBP[code] } else { INTER_CBP[code] }
            }
        } else { ((kind-1)/12)*15 + (((kind-1)/4)%3)*16 };
        if kind == 26 && p.transform8 && cbp & 15 != 0 && allow_large {
            large = use_large(&mut b, &mut entropy, mb)?;
        }
        edges.push(if large {
            Edges::Transform8
        } else if kind == 26 && cbp & 15 == 0 && allow_large {
            // B_Direct (type 0) may have four different predictions.
            let single = if slice_type == 0 { mb_type == 0 } else { mb_type >= 1 && mb_type <= 3 };
            if single { Edges::NoLuma16 } else { Edges::NoLuma8 }
        } else {
            Edges::All
        });
        if cbp != 0 || (kind > 0 && kind <= 24) {
            let delta = if let Some(c) = &mut entropy { c.delta(&mut b)? } else { b.se()? };
            if delta < -26 || delta > 25 { return None; }
            qp = (qp + delta as i64 + 52) % 52;
        }
        let qpc = chroma_qp(qp as usize, p.chroma_offset);
        qps.push((qp as usize, qpc));
        // Inter prediction has filled all three planes. With no coded
        // block there are no residual elements or contexts to consume.
        if kind != 26 || cbp != 0 {
            context.residuals(&mut b, &mut entropy, out, mb, kind, cbp, qp as usize, qpc, large)?;
        }
        if let Some(c) = &mut entropy { c.finish(&mut b, mb, mb+1 == end)?; }
        mb += 1;
    }
    if !p.cabac { trailing(&mut b)?; }
    if first == 0 {
        frame.header = Some(header);
        frame.idr_id = idr_id;
    }
    Some(())
}

fn picture(p: &Params, slices: &[Slice], dpb: &Dpb) -> Option<Frame> {
    let total = p.cols*p.rows;
    // Small pictures and mid-row slice starts stay serial. Keep thread
    // count and the total temporary storage independent of NAL count.
    let parallel = total >= 3000 && slices.len() >= 2 && slices.len() <= 4
        && slices.iter().all(|s| s.first % p.cols == 0);
    if parallel {
        let mut parts = Vec::new();
        for _ in 1..slices.len() { parts.push(None); }
        let main = std::thread::scope(|scope| {
            for (j, slot) in parts.iter_mut().enumerate() {
                let unit = &slices[j+1];
                let end = if j+2 == slices.len() { total } else { slices[j+2].first };
                let start = std::thread::Builder::new().spawn_scoped(scope, move || {
                    let mut part = Frame::new(p, unit.first, (end-unit.first)/p.cols);
                    if slice(p, unit, end, dpb, &mut part).is_some() && part.prepare_filter(p).is_some() {
                        *slot = Some(part);
                    }
                });
                if start.is_err() { return None; }
            }
            let mut frame = Frame::new(p, 0, p.rows);
            let ok = slice(p, &slices[0], slices[1].first, dpb, &mut frame);
            Some(ok.and_then(|_| frame.prepare_filter(p)).map(|_| frame))
        });
        // A thread refusal falls back to serial decoding. An invalid
        // slice must still reject the whole picture before DPB insertion.
        if let Some(result) = main {
            let mut frame = result?;
            for part in parts { frame.append(part?)?; }
            return Some(frame);
        }
    }
    let mut frame = Frame::new(p, 0, p.rows);
    for i in 0..slices.len() {
        // The next address bounds the slice. CABAC end_of_slice_flag
        // and CAVLC trailing bits are checked independently.
        let end = if i+1 == slices.len() { total } else { slices[i+1].first };
        slice(p, &slices[i], end, dpb, &mut frame)?;
    }
    Some(frame)
}

pub struct Decoder {
    p: Params,
    width: usize,
    height: usize,
    length: usize,
    dpb: Dpb,
    sps: Vec<u8>,
    pps: Vec<u8>,
}

impl Decoder {
    pub fn prefix(&self) -> crate::video_color::Prefix { self.p.prefix }

    pub fn new(avcc: &[u8], width: usize, height: usize) -> Option<Decoder> {
        if avcc.len() < 12 || avcc[0] != 1 || avcc[4] & 252 != 252
            || avcc[5] != 225 { return None; }
        let length = (avcc[4] & 3) as usize + 1;
        if length == 3 { return None; }
        let end = 8 + u16::from_be_bytes([avcc[6], avcc[7]]) as usize;
        if end <= 8 || end+3 >= avcc.len() || avcc[end] != 1 { return None; }
        let size = u16::from_be_bytes([avcc[end+1], avcc[end+2]]) as usize;
        if size == 0 || end+3+size > avcc.len() { return None; }
        let extra = &avcc[end+3+size..];
        if !extra.is_empty() && (avcc[1] != 100 || extra != b"\xfd\xf8\xf8\x00") { return None; }
        let sps = avcc[8..end].to_vec();
        let pps = avcc[end+3..end+3+size].to_vec();
        if sps.len() < 4 || avcc[1] != sps[1] || sps[0] & 159 != 7 || pps[0] & 159 != 8 { return None; }
        let p = params(&sps, &pps, width, height)?;
        Some(Decoder { p, width, height, length, dpb: Dpb::new(), sps, pps })
    }

    pub fn decode(&mut self, sample: &[u8], mut cropped: Vec<u8>) -> Option<Vec<u8>> {
        let mut pos = 0;
        let total = self.p.cols*self.p.rows;
        let mut slices: Vec<Slice> = Vec::new();
        while pos < sample.len() {
            let (start, end) = nal_span::next(sample, pos, self.length, false)?;
            let nal = &sample[start..end];
            pos = end;
            if nal[0] & 128 != 0 { return None; }
            match nal[0] & 31 {
                1 | 5 => {
                    let data = rbsp(nal)?;
                    let first = Bits::new(&data).ue()?;
                    if first >= total || (slices.is_empty() && first != 0) { return None; }
                    if let Some(last) = slices.last() {
                        if first <= last.first { return None; }
                    }
                    slices.push(Slice { nal: nal[0], data, first });
                }
                7 => if nal != self.sps.as_slice() { return None; },
                8 => if nal != self.pps.as_slice() { return None; },
                6 | 9 | 10 | 11 | 12 => (),
                _ => return None,
            }
        }
        if slices.is_empty() { return None; }
        let mut frame = picture(&self.p, &slices, &self.dpb)?;
        frame.deblock(&self.p)?;
        let header = frame.header?;
        let pixels = frame.pixels;
        let mut base = 0;
        for plane in 0..3 {
            let div = if plane == 0 { 1 } else { 2 };
            let stride = self.p.cols*16/div;
            for r in 0..self.height/div {
                let start = base + (r+self.p.y/div)*stride + self.p.x/div;
                cropped.extend_from_slice(&pixels[start..start+self.width/div]);
            }
            base += stride * (self.p.rows*16/div);
        }
        self.dpb.store(header, pixels, frame.motion)?;
        Some(cropped)
    }
}
