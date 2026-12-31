// EBML / Matroska framing (RFC 8794 and RFC 9559). Offsets are absolute;
// an element's bounds exclude its ID and size. Never buffer a whole Cluster.
use std::fs::File;
use crate::video::read_at;

pub struct Element {
    pub id: usize,
    pub start: usize,
    pub end: usize,
}

pub struct Block {
    pub track: usize,
    pub time: i32,
    pub flags: u8,
    pub frames: Vec<(usize, usize)>, // (payload offset, byte length)
}

pub struct Reader<'a> {
    file: &'a mut File,
    length: usize,
    origin: usize,
    cache: Vec<u8>,
    budget: usize,
}

impl<'a> Reader<'a> {
    pub fn new(file: &'a mut File, length: usize) -> Reader<'a> {
        Reader { file, length, origin: 0, cache: Vec::new(), budget: 4_000_000 }
    }

    // Provide at most eight bytes without crossing the parent boundary.
    // Refill at the cursor if a VINT might straddle two 64 KiB windows.
    #[inline(always)]
    fn window(&mut self, pos: usize, end: usize) -> Option<&[u8]> {
        if pos >= end || end > self.length { return None; }
        let count = (end-pos).min(8);
        if pos < self.origin || pos+count-self.origin > self.cache.len() {
            self.origin = pos;
            self.cache.resize((self.length-pos).min(65536), 0u8);
            if read_at(self.file, pos, &mut self.cache).is_none() {
                self.cache.clear();
                return None;
            }
        }
        let offset = pos-self.origin;
        Some(&self.cache[offset..offset+count])
    }

    #[inline(always)]
    fn byte(&mut self, pos: &mut usize, end: usize) -> Option<u8> {
        let b = self.window(*pos, end)?[0];
        *pos += 1;
        Some(b)
    }

    // All-ones denotes unknown length only in element sizes, not in track
    // numbers or lacing deltas. Commit the cursor after a complete VINT.
    fn vint(&mut self, pos: &mut usize, end: usize) -> Option<(usize, usize)> {
        let (value, marker, count) = ebml_bounds::vint(self.window(*pos, end)?)?;
        *pos += count;
        Some((value, marker))
    }

    pub fn next(&mut self, pos: &mut usize, end: usize) -> Option<Element> {
        self.element(pos, end, false)
    }

    // Only the dedicated outer call can consume an unknown-sized Segment.
    // An inner container may itself end at EOF, so end == length is not enough.
    pub fn segment(&mut self, pos: &mut usize) -> Option<Element> {
        self.element(pos, self.length, true)
    }

    fn element(&mut self, pos: &mut usize, end: usize, segment: bool) -> Option<Element> {
        if self.budget == 0 { return None; }
        self.budget -= 1;
        let mut start = *pos;
        let (value, marker) = self.vint(&mut start, end)?;
        let id = ebml_bounds::element_id(value, marker)?;
        let (size, mark) = self.vint(&mut start, end)?;
        let stop = ebml_bounds::stop(id, start, end, self.length, size, mark, segment)?;
        *pos = stop;
        Some(Element { id, start, end: stop })
    }

    pub fn uint(&mut self, e: &Element) -> Option<usize> {
        if e.start >= e.end || e.end-e.start > 8 { return None; }
        let mut pos = e.start;
        let mut value = 0usize;
        while pos < e.end { value = (value << 8) | self.byte(&mut pos, e.end)? as usize; }
        Some(value)
    }

    pub fn float(&mut self, e: &Element) -> Option<f64> {
        let bits = self.uint(e)?;
        let value = match e.end-e.start {
            4 => f32::from_bits(bits as u32) as f64,
            8 => f64::from_bits(bits as u64),
            _ => return None,
        };
        if value > 0.0 && value.is_finite() { Some(value) } else { None }
    }

    pub fn bytes(&mut self, e: &Element, limit: usize) -> Option<Vec<u8>> {
        if e.end > self.length || e.start > e.end || e.end-e.start > limit { return None; }
        if e.start >= self.origin && e.end-self.origin <= self.cache.len() {
            return Some(self.cache[e.start-self.origin..e.end-self.origin].to_vec());
        }
        let mut data = Vec::new();
        data.resize(e.end-e.start, 0u8);
        read_at(self.file, e.start, &mut data)?;
        Some(data)
    }

    fn xiph_size(&mut self, pos: &mut usize, end: usize) -> Option<usize> {
        let mut n = 0usize;
        loop {
            let b = self.byte(pos, end)?;
            n += b as usize;
            if n > 32*1024*1024 || n >= end-*pos { return None; }
            if b != 255 { return Some(n); }
        }
    }

    pub fn block(&mut self, e: &Element) -> Option<Block> {
        if e.id != 0xa3 && e.id != 0xa1 { return None; }
        let mut pos = e.start;
        let (track, _) = self.vint(&mut pos, e.end)?;
        if track == 0 { return None; }
        let hi = self.byte(&mut pos, e.end)?;
        let lo = self.byte(&mut pos, e.end)?;
        let time = i16::from_be_bytes([hi, lo]) as i32;
        let flags = self.byte(&mut pos, e.end)?;
        if flags & 0x70 != 0 || (e.id == 0xa1 && flags & 0x81 != 0) { return None; }
        let lace = (flags >> 1) & 3;
        let count = if lace == 0 { 1 } else { self.byte(&mut pos, e.end)? as usize + 1 };
        if (lace != 0 && count == 1) || e.end-pos < count { return None; }
        let mut frames = Vec::with_capacity(count);
        let mut total = 0;
        let mut previous = 0;
        // Xiph and EBML omit the last length. Fixed lacing has no size table.
        // A frame is not addressable until all size fields have been read.
        for i in 0..count-1 {
            let size = if lace == 1 {
                self.xiph_size(&mut pos, e.end)?
            } else if lace == 2 {
                if (e.end-pos) % count != 0 { return None; }
                (e.end-pos)/count
            } else {
                let (code, marker) = self.vint(&mut pos, e.end)?;
                if i == 0 { code } else {
                    // VINTs have at most 56 value bits. Signed deltas are
                    // biased by 2^(7*width-1)-1, not two's complement.
                    (previous+code).checked_sub(marker/2-1)?
                }
            };
            if size == 0 || size > 32*1024*1024 { return None; }
            previous = size;
            total += size;
            if total >= e.end-pos { return None; }
            frames.push((0usize, size));
        }
        let last = e.end-pos-total;
        if last == 0 || last > 32*1024*1024 { return None; }
        frames.push((0, last));
        for frame in &mut frames {
            frame.0 = pos;
            pos += frame.1;
        }
        Some(Block { track, time, flags, frames })
    }
}
