// AAC-LC, 1024 samples per raw_data_block. The MP4 layer handles encoder
// delay, padding, sample offsets and seek preroll. No ADTS headers here.
use crate::aac_synth::Synth;
use crate::aac_tables::{swb, symbol};
use crate::bits::Bits;

// max_sfb has 6 bits in a long window or 4 in each of up to 8 short groups.
const BANDS: usize = 120;

struct Layout {
    sequence: usize,
    shape: usize,
    bands: usize,
    groups: usize,
    lengths: [usize; 8],
}

impl Layout {
    fn read(b: &mut Bits<'_>, rate: usize) -> Option<Layout> {
        if b.bit()? { return None; } // reserved bit
        let sequence = b.take(2)?;
        let shape = b.take(1)?;
        let short = sequence == 2;
        let bands = b.take(if short { 4 } else { 6 })?;
        if bands >= swb(rate, short)?.len() { return None; }
        let mut lengths = [1usize; 8];
        let mut groups = 1;
        if short {
            for _ in 0..7 {
                if b.bit()? { lengths[groups-1] += 1; } else { groups += 1; }
            }
        } else if b.bit()? {
            return None; // prediction is not part of LC
        }
        Some(Layout { sequence, shape, bands, groups, lengths })
    }

    fn sections(&self, b: &mut Bits<'_>, books: &mut [usize; BANDS]) -> Option<()> {
        let width = if self.sequence == 2 { 3 } else { 5 };
        let escape = (1usize << width) - 1;
        for g in 0..self.groups {
            let mut pos = g * self.bands;
            let stop = pos + self.bands;
            while pos < stop {
                let code = b.take(4)?;
                if code == 12 { return None; } // reserved codebook
                let mut end = pos;
                loop {
                    let extra = b.take(width)?;
                    end += extra;
                    if end > stop { return None; }
                    if extra != escape { break; }
                }
                if end == pos { return None; }
                for book in &mut books[pos..end] { *book = code; }
                pos = end;
            }
        }
        Some(())
    }
}

// Quarter-octave gain. All exponents passed here are in [-155, 155].
fn exp_quarter(x: i32) -> f64 {
    let steps = [1.0, 1.189207115002721, 1.4142135623730951, 1.681792830507429];
    f64::from_bits((((x >> 2) + 1023) as u64) << 52) * steps[(x & 3) as usize]
}

// Codebooks 1..4 are quads; 5..11 are pairs. For unsigned codebooks all
// nonzero sign bits precede the optional escape magnitudes, even for (16,16).
fn tuple(b: &mut Bits<'_>, book: usize, out: &mut [i32]) -> Option<()> {
    let mut index = symbol(b, book)?;
    let radix = [0usize, 3, 3, 3, 3, 9, 9, 8, 8, 13, 13, 17][book];
    let offset = if book <= 2 { 1 } else if book == 5 || book == 6 { 4 } else { 0 };
    let mut i = out.len();
    while i != 0 {
        i -= 1;
        out[i] = (index % radix) as i32 - offset;
        index /= radix;
    }
    if index != 0 { return None; }
    if offset == 0 {
        for value in &mut out[..] {
            if *value != 0 && b.bit()? { *value = -*value; }
        }
    }
    if book == 11 {
        for value in out {
            if *value == 16 || *value == -16 {
                let mut width = 4;
                while b.bit()? {
                    width += 1;
                    if width > 12 { return None; }
                }
                let magnitude = (1i32 << width) + b.take(width)? as i32;
                *value = if *value > 0 { magnitude } else { -magnitude };
            }
        }
    }
    Some(())
}

// Temporal noise shaping is applied in frequency order after joint stereo,
// before the IMDCT. A short block has at most one filter per short window.
struct Tns {
    start: usize,
    end: usize,
    reverse: bool,
    order: usize,
    taps: [f64; 12],
}

fn tns_limit(rate: usize, short: bool) -> usize {
    if short {
        if rate >= 88200 { 9 } else if rate == 64000 { 10 } else { 14 }
    } else if rate >= 88200 { 31 }
    else if rate == 64000 { 34 }
    else if rate == 48000 { 40 }
    else if rate == 44100 { 42 }
    else if rate == 32000 { 51 }
    else if rate >= 22050 { 46 }
    else if rate >= 11025 { 42 }
    else { 39 }
}

fn read_tns(b: &mut Bits<'_>, layout: &Layout, rate: usize, edges: &[usize]) -> Option<Vec<Tns>> {
    let mut list = Vec::new();
    let short = layout.sequence == 2;
    let limit = layout.bands.min(tns_limit(rate, short));
    let windows = if short { 8 } else { 1 };
    for w in 0..windows {
        let filters = b.take(if short { 1 } else { 2 })?;
        if filters == 0 { continue; }
        let resolution = 3 + b.take(1)?;
        let mut top = edges.len() - 1;
        for _ in 0..filters {
            let length = b.take(if short { 4 } else { 6 })?;
            let order = b.take(if short { 3 } else { 5 })?;
            if order > 12 { return None; }
            let bottom = top.saturating_sub(length);
            if order != 0 {
                let reverse = b.bit()?;
                let width = resolution - b.take(1)?;
                let mut taps = [0.0; 12];
                for k in 0..order {
                    let raw = b.take(width)? as i32;
                    let sign = 1i32 << (width-1);
                    let q = (raw ^ sign) - sign;
                    let div = (1i32 << resolution) + if q < 0 { 1 } else { -1 };
                    let reflect = (std::f64::consts::PI * q as f64 / div as f64).sin();
                    // Convert reflection coefficients to direct LPC coefficients.
                    let last = taps;
                    for j in 0..k { taps[j] = last[j] + reflect * last[k-1-j]; }
                    taps[k] = reflect;
                }
                let start = w*128 + edges[bottom.min(limit)];
                let end = w*128 + edges[top.min(limit)];
                list.push(Tns { start, end, reverse, order, taps });
            }
            top = bottom;
        }
    }
    Some(list)
}

// PNS specifies the band energy, not the actual noise vector. Local seeding
// makes a decoded sample independent of how many earlier packets were skipped.
fn noise_band(seed: &mut u32, scale: f64, output: &mut [f64]) {
    let mut energy = 0.0;
    for x in &mut output[..] {
        *seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        *x = (*seed as i32) as f64;
        energy += *x * *x;
    }
    let multiplier = scale / energy.sqrt();
    for x in output { *x *= multiplier; }
}

struct Channel {
    books: [usize; BANDS],
    gains: [f64; BANDS],
    spectrum: [f64; 1024],
    filters: Vec<Tns>,
}

impl Channel {
    fn new() -> Channel {
        Channel { books: [0; BANDS], gains: [0.0; BANDS], spectrum: [0.0; 1024], filters: Vec::new() }
    }

    fn apply_tns(&mut self) {
        for f in &self.filters {
            for i in 0..f.end-f.start {
                let pos = if f.reverse { f.end-1-i } else { f.start+i };
                let mut x = self.spectrum[pos];
                for j in 0..i.min(f.order) {
                    let prev = if f.reverse { pos+1+j } else { pos-1-j };
                    x -= f.taps[j] * self.spectrum[prev];
                }
                self.spectrum[pos] = x;
            }
        }
    }

    fn read(&mut self, b: &mut Bits<'_>, rate: usize, layout: &Layout, mut gain: i32,
            pow: &[f64], allow_intensity: bool, seed: &mut u32) -> Option<()> {
        let short = layout.sequence == 2;
        let edges = swb(rate, short)?;
        layout.sections(b, &mut self.books)?;
        let mut intensity = 0;
        let mut noise = gain - 90;
        let mut first_noise = true;
        for i in 0..layout.groups*layout.bands {
            let book = self.books[i];
            if book == 0 { continue; }
            let delta = if book == 13 && first_noise {
                first_noise = false;
                b.take(9)? as i32 - 256
            } else { symbol(b, 0)? as i32 - 60 };
            if book == 13 {
                noise += delta;
                self.gains[i] = exp_quarter(noise.max(-100).min(155)) * 0.5;
            } else if book >= 14 {
                if !allow_intensity { return None; }
                intensity += delta;
                self.gains[i] = exp_quarter(-intensity.max(-155).min(100));
            } else {
                gain += delta;
                if gain < 0 || gain > 255 { return None; }
                // AAC uses a 1/N synthesis convention, Synth uses 2/N.
                self.gains[i] = exp_quarter(gain - 100) * 0.5;
            }
        }
        let mut pulses = [(0usize, 0i32); 4];
        let mut count = 0;
        if b.bit()? {
            if short { return None; }
            count = b.take(2)? + 1;
            let band = b.take(6)?;
            if band + 1 >= edges.len() { return None; }
            let mut index = edges[band];
            for pulse in &mut pulses[..count] {
                index += b.take(5)?;
                if index >= 1024 { return None; }
                *pulse = (index, b.take(4)? as i32);
            }
        }
        if b.bit()? { self.filters = read_tns(b, layout, rate, edges)?; }
        if b.bit()? { return None; } // gain control
        let mut quant = [0i32; 1024];
        let mut window = 0;
        for g in 0..layout.groups {
            // Bitstream order is group -> band -> window, while the IMDCT
            // requires a contiguous spectrum per window.
            for s in 0..layout.bands {
                let book = self.books[g*layout.bands+s];
                if book == 0 || book >= 13 { continue; }
                let width = if book <= 4 { 4 } else { 2 };
                for w in window..window+layout.lengths[g] {
                    let mut pos = 128*w + edges[s];
                    let end = 128*w + edges[s+1];
                    while pos < end {
                        if pos + width > end { return None; }
                        tuple(b, book, &mut quant[pos..pos+width])?;
                        pos += width;
                    }
                }
            }
            window += layout.lengths[g];
        }
        for &(at, amplitude) in &pulses[..count] {
            quant[at] += if quant[at] > 0 { amplitude } else { -amplitude };
        }
        window = 0;
        for g in 0..layout.groups {
            for _ in 0..layout.lengths[g] {
                for s in 0..layout.bands {
                    let band = g*layout.bands+s;
                    let factor = self.gains[band];
                    let start = 128*window+edges[s];
                    let end = 128*window+edges[s+1];
                    if self.books[band] == 13 {
                        noise_band(seed, factor, &mut self.spectrum[start..end]);
                        continue;
                    }
                    for i in start..end {
                        let value = quant[i];
                        let magnitude = if value < 0 { -value } else { value } as usize;
                        if magnitude >= pow.len() { return None; }
                        self.spectrum[i] = pow[magnitude] * if value < 0 { -factor } else { factor };
                    }
                }
                window += 1;
            }
        }
        Some(())
    }
}

fn stereo(rate: usize, layout: &Layout, mask: &[bool; BANDS], l: &mut Channel, r: &mut Channel) -> Option<()> {
    let edges = swb(rate, layout.sequence == 2)?;
    let mut window = 0;
    for g in 0..layout.groups {
        for _ in 0..layout.lengths[g] {
            for s in 0..layout.bands {
                let band = g*layout.bands+s;
                let start = 128*window+edges[s];
                let end = 128*window+edges[s+1];
                if r.books[band] >= 14 {
                    let negative = (r.books[band] == 14) != mask[band];
                    let scale = if negative { -r.gains[band] } else { r.gains[band] };
                    for i in start..end { r.spectrum[i] = l.spectrum[i] * scale; }
                } else if mask[band] && l.books[band] == 13 && r.books[band] == 13 {
                    let ratio = r.gains[band] / l.gains[band];
                    for i in start..end { r.spectrum[i] = l.spectrum[i] * ratio; }
                } else if mask[band] && l.books[band] < 13 && r.books[band] < 13 {
                    for i in start..end {
                        let mid = l.spectrum[i];
                        let side = r.spectrum[i];
                        l.spectrum[i] = mid + side;
                        r.spectrum[i] = mid - side;
                    }
                }
            }
            window += 1;
        }
    }
    Some(())
}

pub struct Decoder {
    rate: usize,
    channels: usize,
    pow: Vec<f64>,
    left: Synth,
    right: Synth,
}

impl Decoder {
    pub fn new(rate: usize, channels: usize) -> Option<Decoder> {
        if channels != 1 && channels != 2 { return None; }
        swb(rate, false)?;
        swb(rate, true)?;
        Some(Decoder { rate, channels, pow: crate::layer3::powers(), left: Synth::new(), right: Synth::new() })
    }

    pub fn reset(&mut self) {
        self.left.reset();
        self.right.reset();
    }

    pub fn decode(&mut self, sample: &[u8]) -> Option<Vec<(i32,i32)>> {
        if sample.is_empty() || sample.len() > 8192 { return None; }
        let mut seed = 0x1f2e3d4cu32;
        for &v in sample { seed = seed.wrapping_mul(1664525).wrapping_add(v as u32); }
        let mut b = Bits::new(sample);
        let pair = self.channels == 2;
        let mut l = Channel::new();
        let mut r = Channel::new();
        let mut layouts = None;
        loop {
            let kind = b.take(3)?;
            if kind == 7 { break; }
            let tag = b.take(4)?;
            if kind == 6 {
                let length = if tag == 15 { 14 + b.take(8)? } else { tag };
                if length > 0 {
                    if b.take(4)? >= 13 { return None; } // not HE-AAC/SBR
                    b.take(4)?;
                    for _ in 1..length { b.take(8)?; }
                }
                continue;
            }
            if layouts.is_some() || kind != (pair as usize) { return None; }
            let common = pair && b.bit()?;
            let mut mask = [false; BANDS];
            let mut gain = 0;
            if !common { gain = b.take(8)? as i32; }
            let layout = Layout::read(&mut b, self.rate)?;
            if common {
                let mode = b.take(2)?;
                if mode == 3 { return None; }
                for flag in &mut mask[..layout.groups*layout.bands] {
                    *flag = mode == 2 || (mode == 1 && b.bit()?);
                }
                gain = b.take(8)? as i32;
            }
            l.read(&mut b, self.rate, &layout, gain, &self.pow, false, &mut seed)?;
            let mut right = (layout.sequence, layout.shape);
            if pair {
                let gain = b.take(8)? as i32;
                if common {
                    r.read(&mut b, self.rate, &layout, gain, &self.pow, true, &mut seed)?;
                    stereo(self.rate, &layout, &mask, &mut l, &mut r)?;
                } else {
                    let separate = Layout::read(&mut b, self.rate)?;
                    r.read(&mut b, self.rate, &separate, gain, &self.pow, false, &mut seed)?;
                    right = (separate.sequence, separate.shape);
                }
            }
            layouts = Some(((layout.sequence, layout.shape), right));
        }
        b.align()?;
        if b.left() != 0 { return None; }
        let (a, c) = layouts?;
        l.apply_tns();
        r.apply_tns();
        let left = self.left.run(&l.spectrum, a.0, a.1)?;
        let mut output = Vec::new();
        if pair {
            let right = self.right.run(&r.spectrum, c.0, c.1)?;
            for i in 0..1024 { output.push((left[i], right[i])); }
        } else {
            for x in left { output.push((x, x)); }
        }
        Some(output)
    }
}
