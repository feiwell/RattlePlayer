// H.265 Main / Main 10, 4:2:0. Independent slices in CTU row order.
// Keep filtered, uncropped references; only crop for display.
use crate::bits::Bits;
use crate::hevc_cabac::{self as ctx, Cabac};
use crate::hevc_params::{self, Header, Params};
use crate::hevc_filter::Filter;
use crate::hevc_dpb::{Dpb, Refs};
use crate::hevc_inter::Motion;
use crate::{hevc_coeff, hevc_intra, hevc_transform};

#[path = "hevc_wpp.rs"]
mod wavefront;

const INTER: usize = 35;

// Most probable intra modes (8.4.2). A neighboring inter PU supplies DC.
fn candidates(left: usize, above: usize) -> [usize;3] {
    if left == above {
        if left < 2 { [0,1,26] }
        else { [left, 2+(left+29)%32, 2+(left-1)%32] }
    } else {
        let last = if left != 0 && above != 0 { 0 }
                   else if left != 1 && above != 1 { 1 } else { 26 };
        [left, above, last]
    }
}

fn intra_mode(b: &mut Bits<'_>, c: &mut Cabac, mpm: bool, mut list: [usize;3]) -> Option<usize> {
    if mpm {
        let i = if c.bypass(b)? == 0 { 0 } else { 1+c.bypass(b)? };
        return Some(list[i]);
    }
    let mut mode = 0;
    for _ in 0..5 { mode = 2*mode + c.bypass(b)?; }
    for i in 0..2 {
        for j in i+1..3 {
            if list[j] < list[i] { let tmp = list[i]; list[i] = list[j]; list[j] = tmp; }
        }
    }
    for v in list { if mode >= v { mode += 1; } }
    Some(mode)
}

fn qp_delta(b: &mut Bits<'_>, c: &mut Cabac) -> Option<i32> {
    let mut value = 0;
    while value < 5 && c.bin(b, ctx::QP_DELTA + (value != 0) as usize)? != 0 { value += 1; }
    if value == 0 { return Some(0); }
    if value == 5 {
        let mut k = 0;
        while c.bypass(b)? != 0 {
            if k >= 4 { return None; }
            value += 1 << k;
            k += 1;
        }
        let mut suffix = 0;
        for _ in 0..k { suffix = suffix*2 + c.bypass(b)? as i32; }
        value += suffix;
    }
    Some(if c.bypass(b)? != 0 { -value } else { value })
}

struct Frame {
    refs: Refs,
    height: usize,
    pixels: Vec<u16>,
    motion: Motion,
    filter: Filter,
    cabac: Cabac,
    // Raster metadata at 4x4 luma granularity. Ready is separate from mode:
    // an intra CU signals all its prediction modes before any TU is decoded.
    cols: usize,
    ready: Vec<bool>,
    modes: Vec<u8>,
    depths: Vec<u8>,
    skipped: Vec<bool>,
    // Store QP' = QpY + 6*(BitDepthY-8), so even negative Main 10 QPs
    // can be predicted with the same unsigned, rounded neighbor average.
    qps: Vec<u8>,
    qp: usize,
    previous: usize,
    need_delta: bool,
}

impl Frame {
    fn new(p: &Params, h: &Header, b: &mut Bits<'_>, refs: Refs, height: usize,
           output_only: bool, reuse: Option<(Vec<u16>,Motion)>) -> Option<Frame> {
        if height == 0 || height%8 != 0 || height > p.height { return None; }
        // WPP workers own their prediction scratch and overwrite every
        // destination row before the picture can be filtered or stored.
        let cells = if output_only { 0 } else { p.width*height/16 };
        let (pixels,motion) = if let Some(pair) = reuse {
            if !output_only || height != p.height || pair.0.len() != p.width*height*3/2
                || pair.1.field.cells.len() != p.width*height/16 { return None; }
            pair
        } else {
            let mut pixels = Vec::new();
            pixels.resize(p.width*height*3/2, 0u16);
            (pixels,Motion::new(p.width,height,p.ctb))
        };
        let mut ready = Vec::new();
        let mut modes = Vec::new();
        let mut depths = Vec::new();
        let mut skipped = Vec::new();
        let mut qps = Vec::new();
        ready.resize(cells, false);
        modes.resize(cells, 1u8);
        depths.resize(cells, 0u8);
        skipped.resize(cells, false);
        qps.resize(cells, h.qp as u8);
        // CABAC initialization uses Clip3(0, 51, SliceQpY), not QP'.
        let init_qp = h.qp.saturating_sub(6*(p.depth-8));
        Some(Frame { refs, height, pixels, motion,
            filter: Filter::new(p.width,height,p.ctb,p.depth),
            cabac: Cabac::new(b,h.init,init_qp)?, cols: p.width/4, ready, modes, depths, skipped, qps,
            qp: h.qp, previous: h.qp, need_delta: false })
    }

    fn index(&self, x: usize, y: usize) -> usize { y/4*self.cols+x/4 }

    fn modes(&mut self, b: &mut Bits<'_>, p: &Params, x: usize, y: usize, log: usize, nxn: bool) -> Option<usize> {
        let count = if nxn { 4 } else { 1 };
        let step = 1usize << (log-nxn as usize);
        let mut mpm = [false;4];
        for i in 0..count { mpm[i] = self.cabac.bin(b,ctx::PREV_INTRA)? != 0; }
        for i in 0..count {
            let px = x+i%2*step;
            let py = y+i/2*step;
            let at = self.index(px,py);
            let a = if px == 0 { 1 } else { self.modes[at-1] as usize };
            // MPM derivation, unlike sample prediction, cannot cross the top CTB edge.
            let t = if py % (1 << p.ctb) == 0 { 1 } else { self.modes[at-self.cols] as usize };
            let mode = intra_mode(b, &mut self.cabac, mpm[i], candidates(a,t))?;
            for dy in 0..step/4 {
                for dx in 0..step/4 { self.modes[at+dy*self.cols+dx] = mode as u8; }
            }
        }
        let luma = self.modes[self.index(x,y)] as usize;
        if self.cabac.bin(b,ctx::INTRA_CHROMA)? == 0 { return Some(luma); }
        let index = 2*self.cabac.bypass(b)? + self.cabac.bypass(b)?;
        let chroma = [0usize,26,10,1][index];
        Some(if chroma == luma { 34 } else { chroma })
    }

    fn component(&mut self, b: &mut Bits<'_>, p: &Params, plane: usize, x: usize, y: usize,
                 log: usize, mode: usize, coded: bool, qp: usize) -> Option<()> {
        let area = p.width*self.height;
        let size = if plane == 0 { area } else { area/4 };
        let offset = if plane == 0 { 0 } else { area+(plane-1)*size };
        let stride = if plane == 0 { p.width } else { p.width/2 };
        let pixels = &mut self.pixels[offset..offset+size];
        if mode != INTER {
            hevc_intra::predict(pixels,stride,x,y,log,mode,plane==0,p.strong,&self.ready,self.cols,p.depth)?;
        }
        if coded {
            let skip = p.transform_skip && log == 2 && self.cabac.bin(b,ctx::TRANSFORM_SKIP+(plane!=0) as usize)? != 0;
            let mut coeff = [0i32;1024];
            let dc = hevc_coeff::decode(b,&mut self.cabac,log,plane,mode,p.sign_hide,&mut coeff)?;
            let dst = plane == 0 && log == 2 && mode != INTER;
            hevc_transform::add(pixels,stride,x,y,log,qp,dst,skip,&coeff,dc,p.depth)?;
        }
        Some(())
    }

    // One chroma transform covers all four 4x4 luma leaves of an 8x8 TU.
    // Its coded block flags are signalled by the parent, its data by leaf 3.
    fn transform(&mut self, b: &mut Bits<'_>, p: &Params, h: &Header, x: usize, y: usize,
                 log: usize, depth: usize, max_depth: usize, force: bool, part: usize,
                 chroma: usize, parent: [bool;2]) -> Option<()> {
        let intra = chroma != INTER;
        let split = log > p.max_tb || (depth == 0 && force)
            || (log > p.min_tb && depth < max_depth && self.cabac.bin(b,ctx::SPLIT_TU+5-log)? != 0);
        let mut cbf = parent;
        if log > 2 {
            for i in 0..2 {
                if parent[i] { cbf[i] = self.cabac.bin(b,ctx::CBF_CHROMA+depth)? != 0; }
            }
        }
        if split {
            if log <= 2 { return None; }
            let half = 1usize << (log-1);
            for i in 0..4 {
                self.transform(b,p,h,x+i%2*half,y+i/2*half,log-1,depth+1,max_depth,false,i,chroma,cbf)?;
            }
            return Some(());
        }
        let luma = if intra || depth != 0 || cbf[0] || cbf[1] {
            self.cabac.bin(b,ctx::CBF_LUMA+(depth==0) as usize)? != 0
        } else { true };
        if self.need_delta && (luma || cbf[0] || cbf[1]) {
            let delta = qp_delta(b,&mut self.cabac)?;
            self.qp = hevc_qp::update(self.qp, delta, p.depth)?;
            self.need_delta = false;
        }
        let at = self.index(x,y);
        let mode = if intra { self.modes[at] as usize } else { INTER };
        self.component(b,p,0,x,y,log,mode,luma,self.qp)?;
        if log > 2 || part == 3 {
            let cx = if log == 2 { (x-4)/2 } else { x/2 };
            let cy = if log == 2 { (y-4)/2 } else { y/2 };
            for i in 0..2 {
                let qp = hevc_transform::chroma_qp(self.qp,if i == 0 { h.cb } else { h.cr },p.depth);
                self.component(b,p,i+1,cx,cy,(log-1).max(2),chroma,cbf[i],qp)?;
            }
        }
        self.filter.mark(x,y,log,self.qp,intra,luma);
        for j in 0..1usize<<(log-2) {
            for i in 0..1usize<<(log-2) { self.ready[at+j*self.cols+i] = true; }
        }
        Some(())
    }

    fn coding_unit(&mut self, b: &mut Bits<'_>, p: &Params, h: &Header, x: usize, y: usize,
                   log: usize, decoder: &Decoder) -> Option<()> {
        let at = self.index(x,y);
        let size = 1usize << log;
        let skip = if h.intra { false } else {
            let a = x != 0 && self.skipped[at-1];
            let t = y > h.top && self.skipped[at-self.cols];
            self.cabac.bin(b,ctx::SKIP+a as usize+t as usize)? != 0
        };
        let intra = h.intra || (!skip && self.cabac.bin(b,ctx::PRED_MODE)? != 0);
        let mut chroma = INTER;
        let mut residual = true;
        let force;
        let max_depth;
        if intra {
            let nxn = log == p.min_cb && self.cabac.bin(b,ctx::PART_MODE)? == 0;
            chroma = self.modes(b,p,x,y,log,nxn)?;
            force = nxn;
            max_depth = p.intra_depth + nxn as usize;
        } else {
            let merged = self.motion.predict(b,&mut self.cabac,x,y,log,skip,p,h,
                                             &decoder.dpb,&self.refs,&mut self.pixels)?;
            residual = !skip && (merged || self.cabac.bin(b,ctx::ROOT_CBF)? != 0);
            force = p.inter_depth == 0 && !self.motion.full();
            max_depth = p.inter_depth;
        }
        if residual {
            self.transform(b,p,h,x,y,log,0,max_depth,force,0,chroma,[true;2])?;
        } else {
            self.filter.mark(x,y,log,self.qp,false,false);
        }
        if p.cu_qp { self.filter.set_qp(x,y,log,self.qp); }
        for j in 0..size/4 {
            for i in 0..size/4 {
                let index = at+j*self.cols+i;
                self.ready[index] = true;
                self.depths[index] = (p.ctb-log) as u8;
                self.skipped[index] = skip;
                self.qps[index] = self.qp as u8;
            }
        }
        Some(())
    }

    fn tree(&mut self, b: &mut Bits<'_>, p: &Params, h: &Header, x: usize, y: usize,
            log: usize, decoder: &Decoder) -> Option<()> {
        let size = 1usize << log;
        let at = self.index(x,y);
        let depth = p.ctb-log;
        let outside = x+size > p.width || y+size > self.height;
        let split = if outside { true } else if log == p.min_cb { false } else {
            let a = x != 0 && self.depths[at-1] as usize > depth;
            let t = y > h.top && self.depths[at-self.cols] as usize > depth;
            self.cabac.bin(b,ctx::SPLIT_CU+a as usize+t as usize)? != 0
        };
        // A quantization group is a leaf at or above qp_depth, or the
        // complete subtree rooted at qp_depth. It signals at most one delta.
        let group = p.cu_qp && (depth == p.qp_depth || (!split && depth < p.qp_depth));
        if group {
            let ctb = 1usize << p.ctb;
            let a = if x%ctb == 0 { self.previous } else { self.qps[at-1] as usize };
            let t = if y%ctb == 0 { self.previous } else { self.qps[at-self.cols] as usize };
            self.qp = (a+t+1)/2;
            self.need_delta = true;
        }
        if split {
            if log <= p.min_cb { return None; }
            for i in 0..4 {
                let cx = x+i%2*(size/2);
                let cy = y+i/2*(size/2);
                if cx < p.width && cy < self.height { self.tree(b,p,h,cx,cy,log-1,decoder)?; }
            }
        } else { self.coding_unit(b,p,h,x,y,log,decoder)?; }
        if group { self.previous = self.qp; }
        Some(())
    }

    fn reconstruct<'a>(&mut self, b: &mut Bits<'a>, data: &'a [u8], ends: &[usize],
                       h: &Header, rows: (usize,usize), decoder: &Decoder) -> Option<()> {
        let p = &decoder.params;
        let size = 1usize << p.ctb;
        let cols = (p.width+size-1)/size;
        let (first, limit) = rows;
        self.filter.begin_slice(h.top, (limit*size).min(p.height), h.across, h.deblock, h.beta, h.tc)?;
        if first != 0 {
            // Only the immediately preceding 4x4 row can be consulted by
            // intra prediction. Keep all samples and motion for filtering.
            let at = h.top/4*self.cols;
            self.ready[at-self.cols..at].fill(false);
            self.qp = h.qp;
            self.previous = h.qp;
            self.need_delta = false;
            self.cabac = Cabac::new(b, h.init, h.qp.saturating_sub(6*(p.depth-8)))?;
        }
        let mut saved = self.cabac.save();
        for j in first..limit {
            // Decode wavefront substreams serially. Only probability states
            // propagate from the second CTU above; the arithmetic engine and
            // the previous QP restart at each independently bounded row.
            if p.wpp && j > first {
                let row = j - first;
                let end = if row < ends.len() { ends[row] } else { data.len() };
                b.data = &data[..end];
                self.previous = h.qp;
                self.cabac.restart_row(b,&saved)?;
            }
            for i in 0..cols {
                let x = i*size;
                let y = j*size;
                if h.sao_y || h.sao_c { self.filter.sao(b,&mut self.cabac,x,y,h.sao_y,h.sao_c)?; }
                self.tree(b,p,h,x,y,p.ctb,decoder)?;
                if p.wpp && i == 1 { saved = self.cabac.save(); }
                if (self.cabac.terminate(b)? != 0) != (i+1 == cols && j+1 == limit) { return None; }
            }
            if p.wpp && j+1 < limit {
                if self.cabac.terminate(b)? != 1 || !aligned_end(b,false) { return None; }
            }
        }
        if !aligned_end(b,true) { return None; }
        Some(())
    }
}

// The last bit read by the terminating arithmetic operation doubles as
// the stop bit (H.265 9.3.4.3.5). Only the final substream may have zero words.
fn aligned_end(b: &mut Bits<'_>, last: bool) -> bool {
    if b.pos == 0 { return false; }
    b.pos -= 1;
    if b.bit() != Some(true) { return false; }
    let n = (8-b.pos%8)%8;
    if b.take(n) != Some(0) { return false; }
    if !last { return b.left() == 0; }
    if b.left()%16 != 0 { return false; }
    while b.left() != 0 { if b.take(16) != Some(0) { return false; } }
    true
}

pub struct Decoder {
    params: Params,
    width: usize,
    height: usize,
    dpb: Dpb,
    spare: Option<(Vec<u16>,Motion)>,
}

struct Slice {
    header: Header,
    data: Vec<u8>,
    pos: usize,
    ends: Vec<usize>,
}

impl Slice {
    fn parse(p: &Params, nal: &[u8], kind: usize) -> Option<Slice> {
        let data = hevc_params::rbsp(nal)?;
        let mut b = Bits::new(&data);
        let header = p.header(&mut b, kind)?;
        let pos = b.pos;
        let ends = if header.entries.is_empty() { Vec::new() }
            else { hevc_params::row_ends(nal, pos/8, &header.entries)? };
        Some(Slice { header, data, pos, ends })
    }

    fn bits(&self) -> Bits<'_> {
        let end = self.ends.first().copied().unwrap_or(self.data.len());
        Bits { data: &self.data[..end], pos: self.pos }
    }
}

impl Decoder {
    pub fn new(config: &[u8], width: usize, height: usize) -> Option<Decoder> {
        let params = hevc_params::new(config,width,height)?;
        if params.depth != 8 && params.depth != 10 { return None; }
        Some(Decoder { params, width, height, dpb: Dpb::new(), spare: None })
    }

    pub fn depth(&self) -> usize { self.params.depth }

    pub fn prefix(&self) -> crate::video_color::Prefix { self.params.prefix }

    fn vcl<'a>(&self, sample: &'a [u8]) -> Option<Vec<&'a [u8]>> {
        let p = &self.params;
        let mut pos = 0;
        let mut slices: Vec<&[u8]> = Vec::new();
        let rows = ((p.height-1)>>p.ctb)+1;
        let mut units = 0;
        while pos < sample.len() {
            if units >= 4096 { return None; }
            units += 1;
            let (start, end) = nal_span::next(sample, pos, p.length, true)?;
            let nal = &sample[start..end];
            pos = end;
            if nal[0]&0x81 != 0 || nal[1]>>3 != 0 || nal[1]&7 == 0 { return None; }
            let kind = (nal[0]>>1) as usize;
            match kind {
                0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 19 | 20 | 21 => {
                    if slices.len() >= rows || nal.len() < 3
                        || (nal[2]&128 != 0) != slices.is_empty() { return None; }
                    // The complete picture has a single NAL kind and temporal ID.
                    if !slices.is_empty() && nal[..2] != slices[0][..2] { return None; }
                    slices.push(nal);
                }
                32 | 33 | 34 => if !p.matches(nal) { return None; },
                35 | 36 | 37 | 38 | 39 | 40 => (),
                _ => return None,
            }
        }
        if slices.is_empty() { None } else { Some(slices) }
    }

    pub fn is_rasl(&self, sample: &[u8]) -> Option<bool> {
        let kind = self.vcl(sample)?[0][0] >> 1;
        Some(kind == 8 || kind == 9)
    }

    pub fn decode(&mut self, sample: &[u8], mut out: Vec<u8>) -> Option<Vec<u8>> {
        let p = &self.params;
        let nals = self.vcl(sample)?;
        let kind = (nals[0][0] >> 1) as usize;
        let tid = nals[0][1] as usize - 1;
        let cols = ((p.width-1)>>p.ctb)+1;
        let total = cols * (((p.height-1)>>p.ctb)+1);
        let mut slices: Vec<Slice> = Vec::with_capacity(nals.len());
        let mut plan = Vec::with_capacity(nals.len());
        for nal in nals {
            let s = Slice::parse(p, nal, kind)?;
            if let Some(prev) = slices.last() {
                // One DPB plan per picture. Reference indices in the motion
                // field must name the same pictures in every slice.
                let a = &prev.header;
                let h = &s.header;
                if h.poc != a.poc || h.no_prior != a.no_prior
                    || h.intra != a.intra || h.b_slice != a.b_slice || h.rps != a.rps
                    || h.active != a.active || h.modification != a.modification { return None; }
            }
            plan.push((s.header.first_ctu, s.ends.len()));
            slices.push(s);
        }
        // Validate the entire row partition before allocating the frame.
        // A successful plan assigns each CTU row exactly once.
        if !slice_rows::picture(p.width, p.height, p.ctb, p.wpp, &plan) { return None; }
        let first = &slices[0].header;
        let refs = self.dpb.prepare(p, first, kind, tid)?;
        let mut b = slices[0].bits();
        let mut parallel = p.wpp && p.width >= 1280 && p.height >= 720 && p.ctb >= 5 && slices.len() == 1;
        let spare = self.spare.take();
        let mut frame = Frame::new(p,first,&mut b,refs,p.height,parallel,if parallel { spare } else { None })?;
        if parallel && !wavefront::reconstruct(&mut frame,self,&slices[0],kind,tid)? {
            // No worker could be supplied. Discard the incomplete picture
            // before the ordinary serial path sees it.
            drop(frame);
            b = slices[0].bits();
            frame = Frame::new(p,first,&mut b,self.dpb.prepare(p,first,kind,tid)?,p.height,false,None)?;
            parallel = false;
        }
        if !parallel {
            for i in 0..slices.len() {
                let s = &slices[i];
                let stop = if i+1 < plan.len() { plan[i+1].0 } else { total };
                let rows = (plan[i].0/cols, stop/cols);
                if i != 0 { b = s.bits(); }
                frame.reconstruct(&mut b, &s.data, &s.ends, &s.header, rows, self)?;
            }
        }
        frame.filter.finish_deblock(&mut frame.pixels, &frame.motion, first.pps_cb, first.pps_cr, &frame.refs, parallel)?;
        // Both protocols are planar Y, Cb, Cr. Main 10 carries the native
        // low ten bits in LE words (yuv420p10le), NOT left-justified P010.
        let unit = if p.depth == 10 { 2 } else { 1 };
        out.resize(self.width*self.height*3/2*unit,0);
        let area = p.width*p.height;
        let bytes = self.width*self.height*unit;
        let (y,uv) = frame.pixels.split_at_mut(area);
        let (y_out,uv_out) = out.split_at_mut(bytes);
        let finish = |plane: usize, first: usize, pixels: &mut [u16], dest: &mut [u8],
                      above: &[u16], below: &[u16]| {
            frame.filter.sao_section(plane,first,pixels,above,below);
            if dest.is_empty() { return; }
            let div = if plane == 0 { 1 } else { 2 };
            let stride = p.width/div;
            let width = self.width/div;
            let origin = (p.top/div).saturating_sub(first)*stride+p.left/div;
            if width == stride {
                pack(&pixels[origin..origin+dest.len()/unit],dest,unit);
            } else {
                for (line,row) in dest.chunks_exact_mut(width*unit).enumerate() {
                    let i = origin+line*stride;
                    pack(&pixels[i..i+width],row,unit);
                }
            }
        };
        let mut chroma = || {
            let (cb,cr) = uv.split_at_mut(area/4);
            let (cb_out,cr_out) = uv_out.split_at_mut(bytes/4);
            finish(1,0,cb,cb_out,&[],&[]);
            finish(2,0,cr,cr_out,&[],&[]);
        };
        if area >= 2560*1440 {
            let mid = ((p.height/2)>>p.ctb)<<p.ctb;
            let split = mid*p.width;
            let above = &y[split-p.width..split].to_vec();
            let below = &y[split..split+p.width].to_vec();
            let (upper,lower) = y.split_at_mut(split);
            let visible = mid.saturating_sub(p.top).min(self.height);
            let (a,b) = y_out.split_at_mut(visible*self.width*unit);
            let mut second = || finish(0,mid,lower,b,above,&[]);
            let mut uv_done = false;
            let mut bottom_done = false;
            std::thread::scope(|scope| {
                uv_done = std::thread::Builder::new().spawn_scoped(scope,&mut chroma).is_ok();
                bottom_done = std::thread::Builder::new().spawn_scoped(scope,&mut second).is_ok();
                finish(0,0,upper,a,&[],below);
            });
            // A refused helper leaves its entire section untouched.
            if !bottom_done { second(); }
            if !uv_done { chroma(); }
        } else if area >= 1280*720 {
            let mut uv_done = false;
            std::thread::scope(|scope| {
                uv_done = std::thread::Builder::new().spawn_scoped(scope,&mut chroma).is_ok();
                finish(0,0,y,y_out,&[],&[]);
            });
            if !uv_done { chroma(); }
        } else {
            finish(0,0,y,y_out,&[],&[]);
            chroma();
        }
        let retired = self.dpb.store(frame.refs,frame.pixels,frame.motion);
        if parallel { self.spare = retired; }
        Some(out)
    }
}

// Keep recycled output surfaces at their full length and write directly
// to each visible row. Conformance cropping may leave a short final vector.
#[inline]
fn pack(row: &[u16], dst: &mut [u8], unit: usize) {
    let mut i = 0;
    if unit == 2 {
        #[cfg(feature = "simd")]
        {
            use std::simd::prelude::*;
            use std::simd::ToBytes;
            while i+16 <= row.len() {
                u16x16::from_slice(&row[i..]).to_le_bytes().copy_to_slice(&mut dst[2*i..]);
                i += 16;
            }
        }
        while i < row.len() {
            dst[2*i..2*i+2].copy_from_slice(&row[i].to_le_bytes());
            i += 1;
        }
    } else {
        #[cfg(feature = "simd")]
        {
            use std::simd::prelude::*;
            while i+16 <= row.len() {
                u16x16::from_slice(&row[i..]).cast::<u8>().copy_to_slice(&mut dst[i..]);
                i += 16;
            }
        }
        while i < row.len() { dst[i] = row[i] as u8; i += 1; }
    }
}
