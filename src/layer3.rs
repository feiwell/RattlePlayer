// MPEG-1 Layer III: side information -> dequantized, reordered spectra.
// All cursors are in bits. Even count1 may not consume the next channel's data.
use crate::mp3_tables::{EDGE, LIN, ROOT};
use crate::synthesis::Synth;

// ISO/IEC 11172-3 scalefactor band boundaries (44.1, 48 and 32 kHz).
const LONG: [[usize; 23]; 3] = [
    [0,4,8,12,16,20,24,30,36,44,52,62,74,90,110,134,162,196,238,288,342,418,576],
    [0,4,8,12,16,20,24,30,36,42,50,60,72,88,106,128,156,190,230,276,330,384,576],
    [0,4,8,12,16,20,24,30,36,44,54,66,82,102,126,156,194,240,296,364,448,550,576],
];
const SHORT: [[usize; 14]; 3] = [
    [0,4,8,12,16,22,30,40,52,66,84,106,136,192],
    [0,4,8,12,16,22,28,38,50,64,80,100,126,192],
    [0,4,8,12,16,22,30,42,58,78,104,138,180,192],
];
const PRE: [i32; 22] = [0,0,0,0,0,0,0,0,0,0,0,1,1,1,1,2,2,3,3,3,2,0];
const SLEN: [(usize,usize); 16] = [
    (0,0),(0,1),(0,2),(0,3),(3,0),(1,1),(1,2),(1,3),
    (2,1),(2,2),(2,3),(3,1),(3,2),(3,3),(4,2),(4,3),
];

// Six-bit prefixes cover the common short codes. Each entry records
// the tree node and the exact number of consumed bits, including zero
// for the empty code. Build once per decoder from the same code trees.
pub type PrefixRow = [(i16, u8); 64];

pub fn prefixes() -> Vec<PrefixRow> {
    let mut table = Vec::with_capacity(ROOT.len());
    for &root in &ROOT {
        let mut row = [(0i16, 0u8); 64];
        for code in 0..64 {
            let mut node = root;
            let mut n = 0;
            while node >= 0 && n < 6 {
                n += 1;
                node = EDGE[node as usize + ((code >> (6 - n)) & 1)];
            }
            row[code] = (node, n as u8);
        }
        table.push(row);
    }
    table
}

struct Reader<'a> {
    bytes: &'a [u8],
    prefixes: &'a [PrefixRow],
    pos: usize,
    end: usize,
}

impl Reader<'_> {
    fn get(&mut self, mut n: usize) -> Option<usize> {
        if n > self.end - self.pos { return None; }
        let mut x = 0;
        while n > 0 {
            let avail = 8 - (self.pos & 7);
            let k = n.min(avail);
            let b = self.bytes[self.pos / 8] as usize;
            x = (x << k) | ((b >> (avail - k)) & ((1 << k) - 1));
            self.pos += k;
            n -= k;
        }
        Some(x)
    }

    fn symbol(&mut self, book: usize) -> Option<usize> {
        let mut node = ROOT[book];
        // Load only complete bytes inside this granule and channel.
        // Short tails and longer code suffixes use the bounded bit walk.
        let i = self.pos / 8;
        if node >= 0 && i + 2 <= self.end / 8 {
            let word = u16::from_be_bytes([self.bytes[i], self.bytes[i+1]]);
            let code = (word >> (10 - self.pos % 8)) & 63;
            let (next, n) = self.prefixes[book][code as usize];
            self.pos += n as usize;
            node = next;
        }
        while node >= 0 {
            if self.pos == self.end { return None; }
            let bit = (self.bytes[self.pos / 8] >> (7 - (self.pos & 7))) & 1;
            self.pos += 1;
            node = EDGE[node as usize + bit as usize];
        }
        Some((-1 - node) as usize)
    }

    fn signed(&mut self, mut v: usize, lin: usize) -> Option<i32> {
        if v == 0 { return Some(0); }
        if v == 15 { v += self.get(lin)?; }
        Some(if self.get(1)? == 0 { v as i32 } else { -(v as i32) })
    }

    fn quad(&mut self, book: usize) -> Option<[i32; 4]> {
        let mask = self.symbol(book)?;
        let mut out = [0; 4];
        for i in 0..4 { out[i] = self.signed((mask >> (3-i)) & 1, 0)?; }
        Some(out)
    }
}

struct Info {
    size: usize,
    pairs: usize,
    gain: i32,
    slen: (usize, usize),
    kind: usize,
    mixed: bool,
    books: [usize; 3],
    regions: [usize; 2],
    sub: [i32; 3],
    pre: bool,
    scale: i32,
    count1: usize,
}

fn side_info(side: &mut Reader<'_>, rate: usize) -> Option<Info> {
    let size = side.get(12)?;
    let pairs = side.get(9)?;
    if pairs > 288 { return None; }
    let gain = side.get(8)? as i32 - 210;
    let slen = SLEN[side.get(4)?];
    let mut kind = 0;
    let mut mixed = false;
    let mut books = [0; 3];
    let mut regions = [36, 576];
    let mut sub = [0; 3];
    if side.get(1)? != 0 {
        kind = side.get(2)?;
        mixed = side.get(1)? != 0;
        if kind == 0 || (kind != 2 && mixed) { return None; }
        books[0] = side.get(5)?;
        books[1] = side.get(5)?;
        for g in &mut sub { *g = side.get(3)? as i32 * 8; }
    } else {
        for book in &mut books { *book = side.get(5)?; }
        let a = side.get(4)? + 1;
        let b = a + side.get(3)? + 1;
        if b > 22 { return None; }
        regions = [LONG[rate][a], LONG[rate][b]];
    }
    if books.contains(&4) || books.contains(&14) { return None; }
    let pre = side.get(1)? != 0;
    let scale = if side.get(1)? == 0 { 2 } else { 4 };
    let count1 = 32 + side.get(1)?;
    Some(Info { size, pairs, gain, slen, kind, mixed, books, regions, sub, pre, scale, count1 })
}

// 2^(quarter/4). The exponent from an MPEG-1 gain is always normal in binary64.
fn gain(quarter: i32) -> f64 {
    let scale = [1.0, 1.189207115002721, 1.4142135623730951, 1.681792830507429];
    f64::from_bits((((quarter >> 2) + 1023) as u64) << 52) * scale[(quarter & 3) as usize]
}

// A monotone cube-root recurrence avoids a general pow per spectral line.
pub fn powers() -> Vec<f64> {
    let mut result = Vec::new();
    result.push(0.0);
    let mut root = 1.0;
    for i in 1..8207 {
        let x = i as f64;
        for _ in 0..5 { root = (root * 2.0 + x / (root * root)) / 3.0; }
        result.push(x * root);
    }
    result
}

fn requant(v: i32, mul: f64, pow: &[f64]) -> f64 {
    if v < 0 { -pow[(-v) as usize] * mul } else { pow[v as usize] * mul }
}

fn spectrum(input: &mut Reader<'_>, info: &Info, reuse: usize, long: &mut [i32;22],
            rate: usize, pow: &[f64], xr: &mut [f64;576]) -> Option<()> {
    let short = info.kind == 2;
    let longs = if !short { 22 } else if info.mixed { 8 } else { 0 };
    let mut window = [[0i32;3];13];
    let first = if info.mixed { 3 } else { 0 };
    for s in 0..longs.min(21) {
        let mask = if s < 6 { 8 } else if s < 11 { 4 } else if s < 16 { 2 } else { 1 };
        if short || reuse & mask == 0 {
            long[s] = input.get(if s < 11 { info.slen.0 } else { info.slen.1 })? as i32;
        }
    }
    if short {
        for s in first..12 {
            for w in 0..3 {
                window[s][w] = input.get(if s < 6 { info.slen.0 } else { info.slen.1 })? as i32;
            }
        }
    }
    let mut raw = [0i32;576];
    let mut i = 0;
    while i < info.pairs * 2 {
        let region = (i >= info.regions[0]) as usize + (i >= info.regions[1]) as usize;
        let book = info.books[region];
        let pair = input.symbol(book)?;
        raw[i] = input.signed(pair & 15, LIN[book])?;
        raw[i+1] = input.signed(pair >> 4, LIN[book])?;
        i += 2;
    }
    while i <= 572 && input.pos < input.end {
        // Part 3 can end in stuffing, never commit an incomplete quadruple.
        if let Some(group) = input.quad(info.count1) {
            raw[i..i+4].copy_from_slice(&group);
            i += 4;
        } else { break; }
    }
    for s in 0..longs {
        let pre = if info.pre { PRE[s] } else { 0 };
        let mul = gain(info.gain - info.scale * (long[s] + pre));
        for k in LONG[rate][s]..LONG[rate][s+1] { xr[k] = requant(raw[k], mul, pow); }
    }
    if short {
        let mut src = 3 * SHORT[rate][first];
        for s in first..13 {
            for w in 0..3 {
                let mul = gain(info.gain - info.sub[w] - info.scale * window[s][w]);
                for k in SHORT[rate][s]..SHORT[rate][s+1] {
                    xr[3*k+w] = requant(raw[src], mul, pow);
                    src += 1;
                }
            }
        }
    }
    Some(())
}

pub fn decode(side: &[u8], payload: &[u8], rate_index: usize, ms: bool, pow: &[f64],
              prefixes: &[PrefixRow], synth: &mut [Synth;2], pcm: &mut [(i32,i32);1152]) -> Option<()> {
    let mono = side.len() == 17;
    let channels = if mono { 1 } else { 2 };
    let mut sidebits = Reader { prefixes, bytes: side, pos: if mono { 14 } else { 12 }, end: side.len()*8 };
    let mut scfsi = [0;2];
    for c in 0..channels { scfsi[c] = sidebits.get(4)?; }
    let mut long = [[0;22];2];
    let mut cursor = 0;
    for granule in 0..2 {
        let mut xr = [[0.0;576];2];
        let mut types = [(0, false);2];
        for c in 0..channels {
            let info = side_info(&mut sidebits, rate_index)?;
            let end = cursor + info.size;
            if end > payload.len()*8 { return None; }
            let mut reader = Reader { prefixes, bytes: payload, pos: cursor, end };
            let reuse = if granule == 0 { 0 } else { scfsi[c] };
            spectrum(&mut reader, &info, reuse, &mut long[c], rate_index, pow, &mut xr[c])?;
            cursor = end;
            types[c] = (info.kind, info.mixed);
        }
        if ms {
            for i in 0..576 {
                let m = xr[0][i] * 0.7071067811865476;
                let s = xr[1][i] * 0.7071067811865476;
                xr[0][i] = m+s;
                xr[1][i] = m-s;
            }
        }
        let mut channel = [[0i32;576];2];
        for c in 0..channels {
            synth[c].granule(&mut xr[c], types[c].0, types[c].1, &mut channel[c]);
        }
        for i in 0..576 {
            pcm[granule*576+i] = (channel[0][i], channel[channels-1][i]);
        }
    }
    Some(())
}
