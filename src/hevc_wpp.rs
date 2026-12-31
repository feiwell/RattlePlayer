// One large WPP slice. Each row consumes its own bounded CABAC substream.
// The previous row publishes immutable bottom edges one CTU at a time.
// Workers never share writable pixels, motion fields or probability states.
use super::{Decoder, Frame, Slice, aligned_end};
use crate::bits::Bits;
use crate::hevc_cabac::States;
use crate::hevc_filter::Sao;
use crate::hevc_mv::Cell;
use std::sync::OnceLock;

const LANES: usize = 4;

struct Edge {
    samples: [u16;128],
    depths: [u8;16],
    skipped: [bool;16],
    motion: [Cell;16],
    offsets: [Sao;3],
}

struct Link {
    edges: Vec<OnceLock<Option<Edge>>>,
    // Only the second CTU supplies CABAC models for the next row.
    // They are ready before publishing its edge, so no extra wait is needed.
    models: OnceLock<States>,
}

// The only spatial dependencies across a CTU row are the last source
// scanline, one line of 4x4 metadata, and an optional SAO merge candidate.
// MPM and QP prediction do not cross the top edge of a CTU.
fn publish(frame: &Frame, end: usize, col: usize, size: usize, cols: usize) -> Edge {
    let width = frame.cols*4;
    let x = col*size;
    let span = size.min(width-x);
    let mut edge = Edge {
        samples: [0;128], depths: [0;16], skipped: [false;16], motion: [(0,0,0,0,0,0);16],
        offsets: frame.filter.offsets[(end/size-1)*cols+col],
    };
    let mut dst = 0;
    let mut base = 0;
    for c in 0..3 {
        let div = if c == 0 { 1 } else { 2 };
        let pos = base+(end/div-1)*(width/div)+x/div;
        edge.samples[dst..dst+span/div].copy_from_slice(&frame.pixels[pos..pos+span/div]);
        dst += span/div;
        base += width*frame.height/(div*div);
    }
    let at = (end/4-1)*frame.cols+x/4;
    let to = at+span/4;
    edge.depths[..span/4].copy_from_slice(&frame.depths[at..to]);
    edge.skipped[..span/4].copy_from_slice(&frame.skipped[at..to]);
    edge.motion[..span/4].copy_from_slice(&frame.motion.field.cells[at..to]);
    edge
}

fn receive(frame: &mut Frame, edge: &Edge, col: usize, size: usize) {
    let width = frame.cols*4;
    let x = col*size;
    let span = size.min(width-x);
    let mut src = 0;
    let mut base = 0;
    for c in 0..3 {
        let div = if c == 0 { 1 } else { 2 };
        let pos = base+(size/div-1)*(width/div)+x/div;
        frame.pixels[pos..pos+span/div].copy_from_slice(&edge.samples[src..src+span/div]);
        src += span/div;
        base += width*frame.height/(div*div);
    }
    let at = (size/4-1)*frame.cols+x/4;
    let to = at+span/4;
    frame.ready[at..to].fill(true);
    frame.depths[at..to].copy_from_slice(&edge.depths[..span/4]);
    frame.skipped[at..to].copy_from_slice(&edge.skipped[..span/4]);
    frame.motion.field.cells[at..to].copy_from_slice(&edge.motion[..span/4]);
    frame.filter.offsets[col] = edge.offsets;
}

// A failed producer must release every dependent row, even for a malformed
// first CTU or a refused thread. Already published edges are immutable.
fn cancel(links: &[Link]) {
    for link in links {
        for slot in &link.edges { let _ = slot.set(None); }
    }
}

fn row(frame: &mut Frame, decoder: &Decoder, s: &Slice, j: usize, initial: &States,
       above: Option<&Link>, below: &Link) -> Option<()> {
    let p = &decoder.params;
    let h = &s.header;
    let size = 1usize << p.ctb;
    let cols = (p.width+size-1)/size;
    let pos = if j == 0 { s.pos } else { s.ends[j-1]*8 };
    let last = j == s.ends.len();
    let end = if last { s.data.len() } else { s.ends[j] };
    let mut bits = Bits { data: &s.data[..end], pos };
    let y = if j == 0 { 0 } else { size };
    let states = if let Some(link) = above {
        receive(frame,link.edges[0].wait().as_ref()?,0,size);
        receive(frame,link.edges[1].wait().as_ref()?,1,size);
        link.models.get()?
    } else { initial };
    frame.cabac.restart_row(&mut bits,states)?;
    frame.previous = h.qp;
    for i in 0..cols {
        if let Some(link) = above {
            if i != 0 && i+1 < cols {
                receive(frame,link.edges[i+1].wait().as_ref()?,i+1,size);
            }
        }
        let x = i*size;
        if h.sao_y || h.sao_c { frame.filter.sao(&mut bits,&mut frame.cabac,x,y,h.sao_y,h.sao_c)?; }
        frame.tree(&mut bits,p,h,x,y,p.ctb,decoder)?;
        if (frame.cabac.terminate(&mut bits)? != 0) != (last && i+1 == cols) { return None; }
        if !below.edges.is_empty() {
            if i == 1 && below.models.set(frame.cabac.save()).is_err() { return None; }
            let edge = publish(frame,y+size,i,size,cols);
            if below.edges[i].set(Some(edge)).is_err() { return None; }
        }
    }
    if !last && frame.cabac.terminate(&mut bits)? != 1 { return None; }
    if !aligned_end(&mut bits,last) { return None; }
    Some(())
}

// Partition the final picture up front. Each lane owns complete, disjoint
// CTU rows, and uses one reusable working band with a top margin.
struct Destination<'a> {
    index: usize,
    y: &'a mut [u16],
    cb: &'a mut [u16],
    cr: &'a mut [u16],
    cells: &'a mut [Cell],
    grid: &'a mut [(u8,u8)],
    offsets: &'a mut [[Sao;3]],
}

impl Destination<'_> {
    fn write(&mut self, band: &Frame, size: usize) -> Option<()> {
        if !band.filter.valid { return None; }
        let width = band.cols*4;
        let area = width*band.height;
        let start = if self.index == 0 { 0 } else { size*width };
        let cb = area+start/4;
        let cr = cb+area/4;
        self.y.copy_from_slice(&band.pixels[start..start+self.y.len()]);
        self.cb.copy_from_slice(&band.pixels[cb..cb+self.cb.len()]);
        self.cr.copy_from_slice(&band.pixels[cr..cr+self.cr.len()]);
        let at = start/16;
        self.cells.copy_from_slice(&band.motion.field.cells[at..at+self.cells.len()]);
        self.grid.copy_from_slice(&band.filter.grid[at..at+self.grid.len()]);
        let first = if self.index == 0 { 0 } else { self.offsets.len() };
        self.offsets.copy_from_slice(&band.filter.offsets[first..first+self.offsets.len()]);
        Some(())
    }
}

fn run(dest: &mut [Destination<'_>], decoder: &Decoder, s: &Slice, kind: usize, tid: usize,
       initial: &States, links: &[Link]) -> Option<()> {
    let p = &decoder.params;
    let h = &s.header;
    let size = 1usize << p.ctb;
    let make_band = |height| {
        let refs = decoder.dpb.prepare(p,h,kind,tid)?;
        let mut band = Frame::new(p,h,&mut s.bits(),refs,height,false,None)?;
        band.filter.begin_slice(0,height,h.across,h.deblock,h.beta,h.tc)?;
        Some(band)
    };
    let mut band = make_band(size*2)?;
    for dst in dest {
        let j = dst.index;
        let height = size + size.min(p.height-j*size);
        if height != band.height { band = make_band(height)?; }
        band.motion.field.origin = j.saturating_sub(1)*size;
        band.motion.field.cells.fill((0,0,0,0,0,0));
        band.ready.fill(false);
        band.modes.fill(1);
        band.depths.fill(0);
        band.skipped.fill(false);
        band.qps.fill(h.qp as u8);
        band.qp = h.qp;
        band.need_delta = false;
        let above = if j == 0 { None } else { Some(&links[j-1]) };
        row(&mut band,decoder,s,j,initial,above,&links[j])?;
        band.filter.deblock_row(&mut band.pixels,&band.motion,if j == 0 { 0 } else { size },
                                h.pps_cb,h.pps_cr,&band.refs)?;
        dst.write(&band,size)?;
    }
    Some(())
}

// True on completion, false on thread refusal. Invalid substreams return
// None. No part of a failed picture becomes a reference or a display frame.
pub(super) fn reconstruct(frame: &mut Frame, decoder: &Decoder, s: &Slice,
                          kind: usize, tid: usize) -> Option<bool> {
    let p = &decoder.params;
    let h = &s.header;
    let size = 1usize << p.ctb;
    let cols = (p.width+size-1)/size;
    let rows = (p.height+size-1)/size;
    if cols < 2 || rows < LANES || h.top != 0 || s.ends.len()+1 != rows { return None; }
    frame.filter.begin_slice(0,p.height,h.across,h.deblock,h.beta,h.tc)?;
    let initial = frame.cabac.save();
    let mut lanes = Vec::with_capacity(LANES);
    for _ in 0..LANES { lanes.push((Vec::with_capacity((rows+LANES-1)/LANES),false)); }
    let mut links = Vec::with_capacity(rows);
    let (y,uv) = frame.pixels.split_at_mut(p.width*p.height);
    let (cb,cr) = uv.split_at_mut(p.width*p.height/4);
    let step = size*p.width;
    let mut y = y.chunks_mut(step);
    let mut cb = cb.chunks_mut(step/4);
    let mut cr = cr.chunks_mut(step/4);
    let mut cells = frame.motion.field.cells.chunks_mut(step/16);
    let mut grid = frame.filter.grid.chunks_mut(step/16);
    let mut offsets = frame.filter.offsets.chunks_mut(cols);
    for j in 0..rows {
        let count = if j+1 < rows { cols } else { 0 };
        let mut edges = Vec::with_capacity(count);
        for _ in 0..count { edges.push(OnceLock::new()); }
        links.push(Link { edges, models: OnceLock::new() });
        lanes[j%LANES].0.push(Destination { index: j, y: y.next()?, cb: cb.next()?, cr: cr.next()?,
            cells: cells.next()?, grid: grid.next()?, offsets: offsets.next()? });
    }
    let links = &links;
    let started = std::thread::scope(|scope| {
        let (primary,workers) = lanes.split_at_mut(1);
        for worker in workers {
            let start = std::thread::Builder::new().spawn_scoped(scope, move || {
                worker.1 = run(&mut worker.0,decoder,s,kind,tid,&initial,links).is_some();
                if !worker.1 { cancel(links); }
            });
            if start.is_err() {
                cancel(links);
                return false;
            }
        }
        primary[0].1 = run(&mut primary[0].0,decoder,s,kind,tid,&initial,links).is_some();
        if !primary[0].1 { cancel(links); }
        true
    });
    if !started { return Some(false); }
    for (_,ok) in lanes { if !ok { return None; } }
    frame.filter.finish_rows();
    Some(true)
}
