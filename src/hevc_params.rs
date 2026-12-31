// H.265 §§7.3, 7.4. Single-layer, short-term references, 8/10-bit 4:2:0.
// Strip emulation-prevention bytes before handing a bounded RBSP to Bits.
use crate::bits::Bits;

fn escaped(nal: &[u8], i: usize, zeros: &mut usize) -> Option<bool> {
    let byte = nal[i];
    if *zeros == 2 {
        if byte <= 2 { return None; }
        if byte == 3 {
            // A VCL NAL may end in an escaped cabac_zero_word.
            if i+1 == nal.len() {
                if nal[0] >= 64 { return None; }
            } else if nal[i+1] > 3 { return None; }
            *zeros = 0;
            return Some(true);
        }
    }
    *zeros = if byte == 0 { *zeros+1 } else { 0 };
    Some(false)
}

pub fn rbsp(nal: &[u8]) -> Option<Vec<u8>> {
    if nal.len() < 3 || nal[0] & 0x81 != 0 || nal[1] == 0 || nal[1] > 7
        || (nal[0] >= 64 && nal[1] != 1) { return None; }
    let mut out = Vec::with_capacity(nal.len()-2);
    let mut zeros = 0;
    for i in 2..nal.len() {
        if !escaped(nal,i,&mut zeros)? { out.push(nal[i]); }
    }
    Some(out)
}

// Offsets are byte distances in the escaped payload, but the slice header
// length and the arithmetic reader's positions are measured in RBSP bytes.
// Walk both coordinates once. Endpoints exclude the final row (NAL end).
pub fn row_ends(nal: &[u8], header_bytes: usize, entries: &[usize]) -> Option<Vec<usize>> {
    if nal.len() < 5 || nal[0] & 0xc1 != 0 || nal[1] == 0 || nal[1] > 7 || header_bytes == 0
        || header_bytes > nal.len()-4 || entries.len() >= 135 { return None; }
    let mut ends = Vec::with_capacity(entries.len());
    if entries.is_empty() { return Some(ends); }
    let mut pos = 2;
    let mut clean = 0;
    let mut zeros = 0;
    while clean < header_bytes {
        if pos == nal.len() { return None; }
        if !escaped(nal,pos,&mut zeros)? { clean += 1; }
        pos += 1;
    }
    for &length in entries {
        if length < 2 || length >= nal.len()-pos { return None; }
        let start = clean;
        for i in pos..pos+length {
            if !escaped(nal,i,&mut zeros)? { clean += 1; }
            else if i == pos { return None; }
        }
        if clean-start < 2 { return None; }
        ends.push(clean);
        pos += length;
    }
    let mut tail = 0;
    while tail < 2 {
        if pos == nal.len() || escaped(nal,pos,&mut zeros)? { return None; }
        pos += 1;
        tail += 1;
    }
    Some(ends)
}

fn align(b: &mut Bits<'_>) -> Option<()> {
    if !b.bit()? { return None; }
    let n = (8-b.pos%8)%8;
    if b.take(n)? != 0 { return None; }
    Some(())
}

fn trailing(b: &mut Bits<'_>) -> Option<()> {
    if b.left() > 8 { return None; }
    align(b)
}

fn supported_profile(id: usize, flags: usize, depth: usize) -> bool {
    if flags & 0x4000 != 0 { return false; } // interlaced source
    match id {
        1 | 3 => depth == 8, // Main, Main Still Picture
        2 => true, // Main 10 also permits 8-bit content
        // Table A.2: x265 signals Main Intra and Main 10 Intra as RExt.
        // Require 4:2:0, intra only, and reject a max-8 constraint at 10 bits.
        4 => flags & 0x0df0 == 0x0da0 && (depth == 8 || flags & 0x0200 == 0),
        _ => false,
    }
}

fn profile(b: &mut Bits<'_>, id: usize, layers: usize, depth: usize) -> Option<()> {
    if b.take(2)? != 0 { return None; }
    b.bit()?; // tier
    if b.take(5)? != id { return None; }
    b.take(32)?; // compatibility flags
    if !supported_profile(id,b.take(16)?,depth) { return None; }
    b.take(32)?;
    b.take(8)?;
    // Each optional sublayer profile occupies 88 bits, excluding its level.
    if layers > 1 {
        let mut flags = [0usize;6];
        for i in 0..layers-1 { flags[i] = b.take(2)?; }
        if b.take((9-layers)*2)? != 0 { return None; }
        for f in flags {
            if f & 2 != 0 { b.take(32)?; b.take(32)?; b.take(24)?; }
            if f & 1 != 0 { b.take(8)?; }
        }
    }
    Some(())
}

fn ordering(b: &mut Bits<'_>, layers: usize) -> Option<(usize,usize)> {
    let count = if b.bit()? { layers } else { 1 };
    let mut capacity = 0;
    let mut reorder = 0;
    for _ in 0..count {
        let size = b.ue()?+1;
        let depth = b.ue()?;
        if size > 16 || depth >= size || size < capacity || depth < reorder { return None; }
        b.ue()?; // max_latency_increase_plus1
        capacity = size;
        reorder = depth;
    }
    Some((capacity,reorder))
}

fn timing(b: &mut Bits<'_>) -> Option<()> {
    if b.take(32)? == 0 || b.take(32)? == 0 { return None; }
    if b.bit()? { b.ue()?; }
    Some(())
}

fn vps_id(nal: &[u8], id: usize, depth: usize) -> Option<(usize,usize,usize,usize)> {
    let data = rbsp(nal)?;
    let mut b = Bits::new(&data);
    let vps = b.take(4)?;
    if b.take(2)? != 3 || b.take(6)? != 0 { return None; }
    let layers = b.take(3)? + 1;
    if layers > 7 || (!b.bit()? && layers == 1) || b.take(16)? != 65535 {
        return None;
    }
    profile(&mut b,id,layers,depth)?;
    let (capacity,reorder) = ordering(&mut b,layers)?;
    if b.take(6)? != 0 || b.ue()? != 0 { return None; }
    if b.bit()? {
        timing(&mut b)?;
        crate::hevc_hrd::vps(&mut b, layers)?;
    }
    if b.bit()? { return None; }
    trailing(&mut b)?;
    Some((vps,layers,capacity,reorder))
}

fn vui(b: &mut Bits<'_>, sublayers: usize) -> Option<crate::video_color::Prefix> {
    let prefix = crate::video_color::vui_prefix(b)?;
    if b.bit()? { b.ue()?; b.ue()?; }
    b.bit()?;
    if b.bit()? { return None; } // field_seq_flag
    b.bit()?;
    if b.bit()? {
        for _ in 0..4 { if b.ue()? != 0 { return None; } }
    }
    if b.bit()? {
        timing(b)?;
        if b.bit()? { crate::hevc_hrd::parameters(b, sublayers)?; }
    }
    if b.bit()? {
        b.take(3)?;
        for _ in 0..5 { b.ue()?; }
    }
    Some(prefix)
}

// Negative deltas nearest first, then positive deltas nearest first. Entries
// retained but not used by this picture remain part of its reference set.
type Rps = Vec<(i32,bool)>;

fn rps(b: &mut Bits<'_>, sets: &[Rps], in_slice: bool, capacity: usize) -> Option<Rps> {
    let mut out = Vec::new();
    if !sets.is_empty() && b.bit()? {
        let back = if in_slice { b.ue()?+1 } else { 1 };
        if back > sets.len() { return None; }
        let src = &sets[sets.len()-back];
        let minus = b.bit()?;
        let step = b.ue()?+1;
        if step > 32768 { return None; }
        let shift = if minus { -(step as i32) } else { step as i32 };
        // Read flags in source order, including the extra zero-delta entry.
        // A shift may move references across the current POC; restore the
        // normative order after excluding the shifted zero (7-61, 7-62).
        for i in 0..src.len()+1 {
            let used = b.bit()?;
            if !used && !b.bit()? { continue; }
            let delta = if i == src.len() { shift } else { src[i].0 + shift };
            if delta == 0 { continue; }
            let mut j = out.len();
            if j+1 >= capacity { return None; }
            out.push((delta,used));
            while j > 0 {
                let prev = out[j-1].0;
                if (delta < 0 && prev < 0 && prev > delta) || (delta > 0 && prev < delta) { break; }
                out[j] = out[j-1];
                j -= 1;
            }
            out[j] = (delta,used);
        }
    } else {
        let counts = [b.ue()?, b.ue()?];
        if counts[0]+counts[1] >= capacity { return None; }
        for group in 0..2 {
            let mut delta = 0i32;
            for _ in 0..counts[group] {
                let step = b.ue()?+1;
                if step > 32768 { return None; }
                delta += if group == 0 { -(step as i32) } else { step as i32 };
                out.push((delta,b.bit()?));
            }
        }
    }
    Some(out)
}

fn index_bits(n: usize) -> usize {
    let mut bits = 0;
    while (1usize << bits) < n { bits += 1; }
    bits
}

type Weights = [Vec<[(i32,i32);3]>;2];

fn signed(b: &mut Bits<'_>, radius: i32) -> Option<i32> {
    let value = b.se()?;
    if value < -radius || value >= radius { return None; }
    Some(value)
}

fn prediction_weights(b: &mut Bits<'_>, active: [usize;2], weights: &mut Weights) -> Option<[usize;3]> {
    let y = b.ue()?;
    if y > 7 { return None; }
    let c = y as i32 + offset(b,7)?;
    if c < 0 || c > 7 { return None; }
    let luma = 1i32 << y;
    let chroma = 1i32 << c;
    let mut total = 0;
    for l in 0..2 {
        let mut yf = [false;15];
        let mut cf = [false;15];
        for i in 0..active[l] { yf[i] = b.bit()?; }
        for i in 0..active[l] {
            cf[i] = b.bit()?;
            total += yf[i] as usize + 2*cf[i] as usize;
        }
        if total > 24 { return None; }
        for i in 0..active[l] {
            let mut w = [(luma,0),(chroma,0),(chroma,0)];
            if yf[i] { w[0] = (luma + signed(b,128)?, signed(b,128)?); }
            if cf[i] {
                for j in 1..3 {
                    let weight = chroma + signed(b,128)?;
                    let add = 128 + signed(b,512)? - ((128*weight) >> c);
                    w[j] = (weight,add.max(-128).min(127));
                }
            }
            weights[l].push(w);
        }
    }
    Some([y,c as usize,c as usize])
}

fn offset(b: &mut Bits<'_>, limit: i32) -> Option<i32> {
    let value = b.se()?;
    if value < -limit || value > limit { return None; }
    Some(value)
}

fn deblocking(b: &mut Bits<'_>) -> Option<(bool,i32,i32)> {
    if b.bit()? { return Some((false,0,0)); }
    Some((true,2*offset(b,6)?,2*offset(b,6)?))
}

pub struct Params {
    pub depth: usize,
    pub prefix: crate::video_color::Prefix,
    pub width: usize,
    pub height: usize,
    pub left: usize,
    pub top: usize,
    pub length: usize,
    pub poc_bits: usize,
    pub sublayers: usize,
    pub max_dpb: usize,
    pub max_reorder: usize,
    pub ctb: usize,
    pub min_cb: usize,
    pub min_tb: usize,
    pub max_tb: usize,
    pub intra_depth: usize,
    pub inter_depth: usize,
    pub qp_depth: usize,
    pub cu_qp: bool,
    pub sign_hide: bool,
    pub transform_skip: bool,
    pub strong: bool,
    pub amp: bool,
    pub wpp: bool,
    sets: [Vec<u8>;3],
    intra_only: bool,
    pps: usize,
    short: Vec<Rps>,
    tmvp: bool,
    sao: bool,
    output_flag: bool,
    cabac_init: bool,
    default_refs: [usize;2],
    base_qp: i32,
    cb: i32,
    cr: i32,
    chroma_offsets: bool,
    weighted: [bool;2],
    across: bool,
    override_filter: bool,
    filter: (bool,i32,i32),
    modify_lists: bool,
}

pub struct Header {
    pub first_ctu: usize,
    pub top: usize,
    pub no_prior: bool,
    pub across: bool,
    pub intra: bool,
    pub b_slice: bool,
    pub rps: Rps,
    pub active: [usize;2],
    pub modification: [Vec<usize>;2],
    pub mvd_l1_zero: bool,
    pub col_list: usize,
    pub col_index: usize,
    pub weighted: bool,
    pub denom: [usize;3],
    pub weights: Weights,
    pub tmvp: bool,
    pub entries: Vec<usize>,
    pub init: usize,
    // QP'Y = SliceQpY + 6*(BitDepthY-8), unlike the clipped CABAC QP.
    pub qp: usize,
    pub cb: i32,
    pub cr: i32,
    pub pps_cb: i32,
    pub pps_cr: i32,
    pub sao_y: bool,
    pub sao_c: bool,
    pub deblock: bool,
    pub beta: i32,
    pub tc: i32,
    pub merge: usize,
    pub poc: usize,
}

fn word(data: &[u8], pos: &mut usize) -> Option<usize> {
    let i = *pos;
    if data.len()-i < 2 { return None; }
    *pos += 2;
    Some(u16::from_be_bytes([data[i],data[i+1]]) as usize)
}

fn arrays(data: &[u8]) -> Option<[Vec<u8>;3]> {
    let mut sets = [Vec::new(), Vec::new(), Vec::new()];
    let mut pos = 23;
    for _ in 0..data[22] {
        if pos >= data.len() || data[pos] & 64 != 0 { return None; }
        let kind = (data[pos] & 63) as usize;
        if !(kind == 32 || kind == 33 || kind == 34 || kind == 39 || kind == 40) { return None; }
        pos += 1;
        let n = word(data,&mut pos)?;
        if n == 0 || (kind <= 34 && n != 1) { return None; }
        for _ in 0..n {
            let len = word(data,&mut pos)?;
            if len < 3 || len > data.len()-pos { return None; }
            let nal = &data[pos..pos+len];
            if nal[0] as usize != kind*2 || nal[1] != 1 { return None; }
            if kind <= 34 {
                if !sets[kind-32].is_empty() { return None; }
                sets[kind-32] = nal.to_vec();
            }
            pos += len;
        }
    }
    if pos != data.len() { return None; }
    Some(sets)
}

pub fn new(hvcc: &[u8], visible_w: usize, visible_h: usize) -> Option<Params> {
    if hvcc.len() < 23 || hvcc.len() > 65536 || hvcc[0] != 1 || hvcc[1] & 192 != 0
        || hvcc[13] & 240 != 240 || hvcc[15] & 252 != 252 || hvcc[16] != 253
        || (hvcc[17] != 248 && hvcc[17] != 250) || hvcc[18] != hvcc[17] || hvcc[21] & 3 == 2
        || visible_w == 0 || visible_w > 4096 || visible_h == 0 || visible_h > 2160 { return None; }
    let length = (hvcc[21] & 3) as usize + 1;
    let id = (hvcc[1] & 31) as usize;
    let depth = 8 + (hvcc[17] & 7) as usize;
    let constraints = u16::from_be_bytes([hvcc[6],hvcc[7]]) as usize;
    if !supported_profile(id,constraints,depth) { return None; }
    let sets = arrays(hvcc)?;
    let (vps,layers,capacity,reorder) = vps_id(&sets[0], id, depth)?;
    let data = rbsp(&sets[1])?;
    let mut b = Bits::new(&data);
    if b.take(4)? != vps { return None; }
    let sublayers = b.take(3)?+1;
    if sublayers > layers || (!b.bit()? && sublayers == 1) { return None; }
    profile(&mut b,id,sublayers,depth)?;
    let sps = b.ue()?;
    if sps > 15 || b.ue()? != 1 { return None; }
    let width = b.ue()?;
    let height = b.ue()?;
    let mut left = 0;
    let mut right = 0;
    let mut top = 0;
    let mut bottom = 0;
    if b.bit()? {
        left = 2*b.ue()?;
        right = 2*b.ue()?;
        top = 2*b.ue()?;
        bottom = 2*b.ue()?;
    }
    if width > 4096 || height > 2160 || left+visible_w+right != width || top+visible_h+bottom != height
        || b.ue()? != depth-8 || b.ue()? != depth-8 { return None; }
    let poc_bits = 4+b.ue()?;
    if poc_bits > 16 { return None; }
    let (max_dpb,max_reorder) = ordering(&mut b,sublayers)?;
    if max_dpb > capacity || max_reorder > reorder { return None; }
    let min_cb = 3+b.ue()?;
    let ctb = min_cb+b.ue()?;
    let min_tb = 2+b.ue()?;
    let max_tb = min_tb+b.ue()?;
    let inter_depth = b.ue()?;
    let intra_depth = b.ue()?;
    if ctb < 4 || ctb > 6 || min_tb >= min_cb || max_tb > ctb || max_tb > 5
        || inter_depth > ctb-min_tb || intra_depth > ctb-min_tb
        || width % (1<<min_cb) != 0 || height % (1<<min_cb) != 0 { return None; }
    if b.bit()? { return None; } // no scaling lists
    let amp = b.bit()?;
    let sao = b.bit()?;
    if b.bit()? { return None; } // no PCM blocks
    let count = b.ue()?;
    if count > 64 { return None; }
    let mut short = Vec::new();
    for _ in 0..count {
        let set = rps(&mut b,&short,false,max_dpb)?;
        short.push(set);
    }
    if b.bit()? { return None; } // no long-term references
    let tmvp = b.bit()?;
    let strong = b.bit()?;
    let prefix = if b.bit()? { vui(&mut b, sublayers)? } else { ([None; 4], (0, 0, 0)) };
    if b.bit()? { return None; } // no SPS extensions
    trailing(&mut b)?;

    let data = rbsp(&sets[2])?;
    let mut b = Bits::new(&data);
    let pps = b.ue()?;
    if pps > 63 || b.ue()? != sps || b.bit()? { return None; }
    let output_flag = b.bit()?;
    if b.take(3)? != 0 { return None; }
    let sign_hide = b.bit()?;
    let cabac_init = b.bit()?;
    let default_refs = [b.ue()?+1,b.ue()?+1];
    if default_refs[0] > 15 || default_refs[1] > 15 { return None; }
    let base_qp = offset(&mut b,26+6*(depth as i32-8))?+26;
    if base_qp > 51 || b.bit()? { return None; } // no constrained intra prediction
    let transform_skip = b.bit()?;
    let cu_qp = b.bit()?;
    let qp_depth = if cu_qp { b.ue()? } else { 0 };
    if qp_depth > ctb-min_cb { return None; }
    let cb = offset(&mut b,12)?;
    let cr = offset(&mut b,12)?;
    let chroma_offsets = b.bit()?;
    let weighted = [b.bit()?,b.bit()?];
    if b.bit()? || b.bit()? { return None; } // transquant bypass, tiles
    let wpp = b.bit()?;
    let across = b.bit()?;
    let mut override_filter = false;
    let mut filter = (true,0,0);
    if b.bit()? {
        override_filter = b.bit()?;
        filter = deblocking(&mut b)?;
    }
    if b.bit()? { return None; }
    let modify_lists = b.bit()?;
    if b.ue()? != 0 || b.bit()? || b.bit()? { return None; }
    trailing(&mut b)?;
    Some(Params { depth, prefix, width, height, left, top, length, poc_bits, sublayers, max_dpb, max_reorder,
        ctb, min_cb, min_tb, max_tb,
        intra_depth, inter_depth, qp_depth, cu_qp, sign_hide, transform_skip, strong, amp, wpp,
        sets, intra_only: id == 3 || id == 4, pps, short, tmvp, sao, output_flag, cabac_init,
        default_refs, base_qp, cb, cr, chroma_offsets, weighted, across, override_filter,
        filter, modify_lists })
}

impl Params {
    // hev1 repeat-headers is common, but dynamic format changes are unsupported.
    pub fn matches(&self, nal: &[u8]) -> bool {
        if nal.len() < 3 { return false; }
        let kind = (nal[0] >> 1) as usize;
        kind >= 32 && kind <= 34 && self.sets[kind-32].as_slice() == nal
    }

    pub fn header(&self, b: &mut Bits<'_>, nal_type: usize) -> Option<Header> {
        let idr = nal_type == 19 || nal_type == 20;
        let irap = idr || nal_type == 21;
        if nal_type > 9 && !irap { return None; }
        let first = b.bit()?;
        let no_prior = irap && b.bit()?;
        if b.ue()? != self.pps { return None; }
        // dependent_slice_segments_enabled_flag was rejected in the PPS.
        let cols = ((self.width-1)>>self.ctb)+1;
        let rows = ((self.height-1)>>self.ctb)+1;
        let first_ctu = if first { 0 } else { b.take(index_bits(cols*rows))? };
        if (!first && first_ctu == 0) || first_ctu >= cols*rows || first_ctu%cols != 0 { return None; }
        let kind = b.ue()?;
        let intra = kind == 2;
        let b_slice = kind == 0;
        if kind > 2 || (!intra && (irap || self.intra_only)) { return None; }
        if self.output_flag && !b.bit()? { return None; }
        let mut poc = 0;
        let mut init = 0;
        let mut set = Vec::new();
        let mut tmvp = false;
        if !idr {
            poc = b.take(self.poc_bits)?;
            if b.bit()? {
                let n = self.short.len();
                let i = b.take(index_bits(n))?;
                if i >= n { return None; }
                set.extend_from_slice(&self.short[i]);
            } else { set = rps(b,&self.short,true,self.max_dpb)?; }
            tmvp = self.tmvp && b.bit()?;
        }
        let mut refs = 0;
        for &(_,used) in &set { refs += used as usize; }
        if refs > 8 || (irap && refs != 0) || (!intra && refs == 0) { return None; }
        let sao_y = self.sao && b.bit()?;
        let sao_c = self.sao && b.bit()?;
        let mut merge = 0;
        let mut active = [0usize;2];
        let mut modification = [Vec::new(),Vec::new()];
        let mut mvd_l1_zero = false;
        let mut col_list = 0;
        let mut col_index = 0;
        let weighted = !intra && self.weighted[b_slice as usize];
        let mut weights = [Vec::new(),Vec::new()];
        let mut denom = [0usize;3];
        if !intra {
            let lists = 1+b_slice as usize;
            let change = b.bit()?;
            for l in 0..lists {
                active[l] = if change { b.ue()?+1 } else { self.default_refs[l] };
                if active[l] > 15 { return None; }
            }
            if self.modify_lists && refs > 1 {
                let bits = index_bits(refs);
                for l in 0..lists {
                    if b.bit()? {
                        for _ in 0..active[l] {
                            let index = b.take(bits)?;
                            if index >= refs { return None; }
                            modification[l].push(index);
                        }
                    }
                }
            }
            mvd_l1_zero = b_slice && b.bit()?;
            let swap = self.cabac_init && b.bit()?;
            init = if b_slice != swap { 2 } else { 1 };
            if tmvp {
                if b_slice && !b.bit()? { col_list = 1; }
                if active[col_list] > 1 { col_index = b.ue()?; }
                if col_index >= active[col_list] { return None; }
            }
            if weighted { denom = prediction_weights(b,active,&mut weights)?; }
            let reduced = b.ue()?;
            if reduced >= 5 { return None; }
            merge = 5-reduced;
        }
        let qp_offset = 6*(self.depth as i32-8);
        let qp = self.base_qp + offset(b,51+qp_offset)? + qp_offset;
        if qp < 0 || qp > 51+qp_offset { return None; }
        let mut cb = self.cb;
        let mut cr = self.cr;
        if self.chroma_offsets {
            cb += offset(b,12)?;
            cr += offset(b,12)?;
            if cb < -12 || cb > 12 || cr < -12 || cr > 12 { return None; }
        }
        let (deblock,beta,tc) = if self.override_filter && b.bit()? { deblocking(b)? } else { self.filter };
        let across = if self.across && (deblock || sao_y || sao_c) { b.bit()? } else { self.across };
        let mut entries = Vec::new();
        if self.wpp {
            let count = b.ue()?;
            if count >= rows - first_ctu/cols { return None; }
            if count > 0 {
                let width = b.ue()?+1;
                if width > 32 { return None; }
                for _ in 0..count { entries.push(b.take(width)?+1); }
            }
        }
        align(b)?;
        if b.left() < 9 { return None; }
        let top = (first_ctu/cols) << self.ctb;
        Some(Header { first_ctu, top, no_prior, across, intra, b_slice, rps: set, active, modification, mvd_l1_zero, col_list, col_index,
                      weighted, denom, weights, tmvp, entries, init, qp: qp as usize, cb, cr, pps_cb: self.cb, pps_cr: self.cr,
                      sao_y, sao_c, deblock, beta, tc, merge, poc })
    }
}
