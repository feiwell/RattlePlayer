// Reordered pictures are indexed in decode order, but consumed by PTS.
// The decoder's reference pictures have a separate lifetime and budget.
struct Entry {
    index: usize,
    pts: usize,
    pixels: Vec<u8>,
}

pub struct FrameCache {
    entries: Vec<Entry>,
    slots: usize,
}

// The writer can hold the current reply and prepare exactly one successor.
// All other pending pictures stay within the ordinary reorder budget.
pub enum Reservation {
    Slot(Vec<u8>),       // reusable storage, possibly still empty
    Successor(Vec<u8>),  // already decoded, freeing its old slot
    Direct,              // decode straight into the next reply
}

fn less_useful(a: usize, b: usize, now: usize) -> bool {
    // Played pictures lose to future pictures. Within each group evict
    // the one farthest from the playhead, without subtracting timestamps.
    if a <= now { a < b } else { b > now && a > b }
}

impl FrameCache {
    pub fn new(slots: usize) -> FrameCache {
        FrameCache { entries: Vec::new(), slots }
    }

    pub fn get(&self, index: usize) -> Option<&[u8]> {
        for frame in &self.entries {
            if frame.index == index { return Some(&frame.pixels); }
        }
        None
    }

    // During a pipelined reply the writer owns the current surface. A
    // speculative decode may reuse only a free slot or already-played data.
    pub fn take(&mut self, index: usize) -> Option<Vec<u8>> {
        let i = self.entries.iter().position(|f| f.index == index)?;
        Some(self.entries.remove(i).pixels)
    }

    pub fn reserve_future(&mut self, now: usize) -> Option<Vec<u8>> {
        if self.entries.len() < self.slots { return Some(Vec::new()); }
        let i = self.entries.iter().position(|f| f.pts <= now)?;
        Some(self.entries.remove(i).pixels)
    }

    pub fn reserve(&mut self, now: usize, coded: usize, successor: usize) -> Option<Reservation> {
        if let Some(spare) = self.reserve_future(now) {
            Some(Reservation::Slot(spare))
        } else if coded == successor {
            Some(Reservation::Direct)
        } else {
            self.take(successor).map(Reservation::Successor)
        }
    }

    pub fn clear(&mut self) {
        self.entries.clear();
    }

    // Keep the nearest unpresented pictures first. Spare space holds recent
    // history for pause and small backward seeks. At most 18 entries to scan.
    // The caller owns the current and next reply buffers separately.
    // Reuse the evicted storage for the next decode, never a live entry.
    pub fn keep(&mut self, index: usize, pts: usize, now: usize, pixels: Vec<u8>) -> Vec<u8> {
        let frame = Entry { index, pts, pixels };
        let mut victim = 0;
        for i in 0..self.entries.len() {
            if self.entries[i].index == index { return frame.pixels; }
            if less_useful(self.entries[i].pts, self.entries[victim].pts, now) {
                victim = i;
            }
        }
        if self.entries.len() < self.slots {
            self.entries.push(frame);
            Vec::new()
        } else if self.slots != 0 && less_useful(self.entries[victim].pts, pts, now) {
            std::mem::replace(&mut self.entries[victim],frame).pixels
        } else {
            frame.pixels
        }
    }
}
