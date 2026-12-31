// H.265 §§8.3.1, 8.3.2 and 8.3.4: short-term reference pictures. The
// container controls display order; POC identifies pictures, not MP4 rows.
use crate::hevc_inter::Motion;
use crate::hevc_params::{Header, Params};

pub struct Picture {
    pub poc: i32,
    pub pixels: Vec<u16>,
    pub motion: Motion,
    // Co-located vectors carry indices into their OWN slice's original lists.
    // Store full POCs, never indices into a DPB that will later be compacted.
    pub pocs: [Vec<i32>;2],
}

pub struct Dpb {
    pub refs: Vec<Picture>,
    prev_tid0: Option<i32>,
}

pub struct Refs {
    pub poc: i32,
    pub lists: [Vec<usize>;2],
    pub pocs: [Vec<i32>;2],
    keep: [bool;16],
    retain: bool,
    update_tid0: bool,
}

impl Dpb {
    pub fn new() -> Dpb { Dpb { refs: Vec::new(), prev_tid0: None } }

    // Build a plan but keep all references alive until reconstruction and
    // filtering have succeeded. A bad slice never partially commits its RPS.
    pub fn prepare(&self, p: &Params, h: &Header, kind: usize, tid: usize) -> Option<Refs> {
        if p.max_dpb == 0 || p.max_dpb > 16 || p.max_reorder >= p.max_dpb
            || tid >= p.sublayers || (kind >= 16 && tid != 0) { return None; }
        let poc = hevc_order::order(self.prev_tid0,h.poc,p.poc_bits,kind)?;
        let retain = kind >= 16 || kind%2 == 1;
        let mut r = Refs { poc, lists: [Vec::new(),Vec::new()], pocs: [Vec::new(),Vec::new()],
                           keep: [false;16], retain, update_tid0: tid == 0 && retain && (kind < 6 || kind > 9) };
        // IDR discards all old pictures. CRA may still list old pictures for
        // leading RASL pictures, but cannot use any to predict its own pixels.
        if kind == 19 || kind == 20 {
            if !h.intra || !h.rps.is_empty() { return None; }
            return Some(r);
        }
        if h.rps.len() >= p.max_dpb || h.rps.len() > 15 { return None; }
        let mut sets = [Vec::new(),Vec::new()];
        let mut kept = 0;
        for &(delta, used) in &h.rps {
            if delta == 0 || (h.intra && used) { return None; }
            let wanted = poc.checked_add(delta)?;
            let mut i = 0;
            while i < self.refs.len() && self.refs[i].poc != wanted { i += 1; }
            if i == self.refs.len() {
                // A fresh CRA seek need not have earlier, unused references.
                if used { return None; }
                continue;
            }
            if r.keep[i] { return None; }
            r.keep[i] = true;
            kept += 1;
            if used { sets[(delta>0) as usize].push(i); }
        }
        // Working planes are u16 at both depths: three bytes per luma
        // sample for 4:2:0, plus the 4x4 motion field. Budget separately
        // from the cropped display cache and the current frame's scratch.
        if !hevc_order::fits(kept, p.max_dpb, p.width, p.height) { return None; }
        if h.intra { return Some(r); }
        for list in 0..if h.b_slice { 2 } else { 1 } {
            let n = h.active[list];
            let changes = &h.modification[list];
            if n == 0 || n > 15 || (!changes.is_empty() && changes.len() != n) { return None; }
            // L0 cycles before/after, L1 cycles after/before. An explicit
            // modification indexes this temporary list, including duplicates.
            for j in 0..n {
                let slot = hevc_order::reference(list, &sets[0], &sets[1], j, changes.get(j).copied())?;
                r.lists[list].push(slot);
                r.pocs[list].push(self.refs[slot].poc);
            }
        }
        if h.tmvp && (h.col_list > 1 || h.col_index >= r.lists[h.col_list].len()) { return None; }
        Some(r)
    }

    // A fully retired reference may supply the next working picture. Never
    // lend an active reference to a worker or retain a second spare picture.
    pub fn store(&mut self, r: Refs, pixels: Vec<u16>, motion: Motion) -> Option<(Vec<u16>,Motion)> {
        let mut spare = None;
        if r.update_tid0 { self.prev_tid0 = Some(r.poc); }
        let mut i = self.refs.len();
        while i != 0 {
            i -= 1;
            if !r.keep[i] {
                let old = self.refs.remove(i);
                if spare.is_none() { spare = Some((old.pixels,old.motion)); }
            }
        }
        if !r.retain { return Some((pixels,motion)); }
        self.refs.push(Picture { poc: r.poc, pixels, motion, pocs: r.pocs });
        spare
    }
}
