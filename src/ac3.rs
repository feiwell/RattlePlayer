// AC-3 syncframes (ITU-R BS.1196-1 §§5,7; ETSI TS 102 366 §§4,6). The container
// supplies one complete frame at a time. Enhanced AC-3 is not this syntax.
use crate::ac3_alloc;
use crate::ac3_synth::Synth;
use crate::bits::Bits;

const RATES: [usize; 3] = [48000, 44100, 32000];
const KBPS: [usize; 19] = [32,40,48,56,64,80,96,112,128,160,192,224,256,320,384,448,512,576,640];
const BANDS: [usize; 5] = [13,25,37,61,253];
const WIDTH: [usize; 16] = [0,5,7,3,7,4,5,6,7,8,9,10,11,12,14,16];
const ROOT_HALF: f64 = 0.7071067811865476;

fn crc(bytes: &[u8]) -> u16 {
    let mut register = 0u16;
    for &v in bytes {
        register ^= (v as u16) << 8;
        for _ in 0..8 {
            let top = register & 0x8000;
            register <<= 1;
            if top != 0 { register ^= 0x8005; }
        }
    }
    register
}

fn skip(b: &mut Bits<'_>, n: usize) -> Option<()> {
    if b.left() < n { return None; }
    b.pos += n;
    Some(())
}

struct Header {
    rate_code: usize,
    mode: usize,
    full: usize,
    lfe: bool,
    center: f64,
    surround: f64,
}

fn header(b: &mut Bits<'_>, rate: usize, channels: usize) -> Option<Header> {
    if b.take(16)? != 0x0b77 { return None; }
    b.take(16)?;
    let rate_code = b.take(2)?;
    let size_code = b.take(6)?;
    if rate_code >= 3 || rate != RATES[rate_code] || size_code >= 38 { return None; }
    let bitrate = KBPS[size_code/2];
    let words = match rate_code {
        0 => 2*bitrate,
        1 => (320*bitrate)/147 + size_code%2,
        _ => 3*bitrate,
    };
    // Word-aligned 5/8 split, including sync in the length but not CRC1.
    let mid = 2*(words/2 + words/8);
    if b.data.len() != words*2 || crc(&b.data[2..mid]) != 0 || crc(&b.data[mid..]) != 0 { return None; }
    if b.take(5)? > 8 { return None; }
    b.take(3)?;
    let mode = b.take(3)?;
    let full = [2usize,1,2,3,3,4,4,5][mode];
    let center = if mode & 1 != 0 && mode != 1 {
        [ROOT_HALF,0.5946035575013605,0.5,0.5946035575013605][b.take(2)?]
    } else { 0.0 };
    let surround = if mode & 4 != 0 { [ROOT_HALF,0.5,0.0,0.5][b.take(2)?] } else { 0.0 };
    if mode == 2 { b.take(2)?; }
    let lfe = b.bit()?;
    if full + lfe as usize != channels { return None; }
    // Dialogue normalization / dynamic range metadata do not change PCM in
    // this playback mode. Dual mono carries a separate second program header.
    for _ in 0..if mode == 0 { 2 } else { 1 } {
        b.take(5)?;
        if b.bit()? { b.take(8)?; }
        if b.bit()? { b.take(8)?; }
        if b.bit()? { b.take(7)?; }
    }
    b.take(2)?;
    for _ in 0..2 { if b.bit()? { b.take(14)?; } }
    if b.bit()? {
        let bytes = b.take(6)? + 1;
        skip(b, 8*bytes)?;
    }
    Some(Header { rate_code, mode, full, lfe, center, surround })
}

// One band allocation state per channel, plus channel zero for coupling.
// It survives the six audio blocks but may never be reused across syncframes.
struct Spectrum {
    start: usize,
    end: usize,
    exps: [u8;256],
    bap: [u8;256],
    snr: [usize;3],
    delta: Vec<(usize,usize,usize)>,
}

impl Spectrum {
    fn new() -> Spectrum {
        Spectrum { start: 0, end: 0, exps: [0;256], bap: [0;256], snr: [0;3], delta: Vec::new() }
    }

    fn exponents(&mut self, b: &mut Bits<'_>, strategy: usize, start: usize, end: usize) -> Option<()> {
        if start >= end || end > 253 { return None; }
        if strategy == 0 {
            if self.start != start || self.end != end { return None; }
            return Some(());
        }
        self.start = start;
        self.end = end;
        let repeat = 1usize << (strategy-1);
        let mut value = b.take(4)? as i32;
        let mut pos = start;
        if start == 0 {
            self.exps[0] = value as u8;
            pos += 1;
        } else {
            value *= 2;
        }
        while pos < end {
            let packed = b.take(7)?;
            if packed >= 125 { return None; }
            for digit in [packed/25, packed/5%5, packed%5] {
                value += digit as i32 - 2;
                if value < 0 || value > 24 { return None; }
                for _ in 0..repeat {
                    if pos < end { self.exps[pos] = value as u8; pos += 1; }
                }
            }
        }
        Some(())
    }
}

struct Coupling {
    active: bool,
    member: [bool;5],
    phase: bool,
    start: usize,
    end: usize,
    bands: usize,
    map: [usize;18],
    gain: [[f64;18];5],
    inverse: [bool;18],
}

impl Coupling {
    fn new() -> Coupling {
        Coupling { active: false, member: [false;5], phase: false, start: 0, end: 0,
                   bands: 0, map: [0;18], gain: [[0.0;18];5], inverse: [false;18] }
    }

    fn update(&mut self, b: &mut Bits<'_>, h: &Header, first: bool) -> Option<()> {
        let previous = self.member;
        if b.bit()? {
            self.active = b.bit()?;
            self.member = [false;5];
            if !self.active { return Some(()); }
            if h.mode < 2 { return None; }
            let mut used = 0;
            for c in 0..h.full {
                self.member[c] = b.bit()?;
                used += self.member[c] as usize;
            }
            if used < 2 { return None; }
            self.phase = h.mode == 2 && b.bit()?;
            let low = b.take(4)?;
            let high = b.take(4)? + 3;
            if high <= low { return None; }
            self.start = 37+low*12;
            self.end = 37+high*12;
            self.bands = 1;
            for i in 1..high-low {
                if !b.bit()? { self.bands += 1; }
                self.map[i] = self.bands-1;
            }
        } else if first { return None; }
        if !self.active { return Some(()); }
        let mut updated = false;
        for c in 0..h.full {
            if !self.member[c] { continue; }
            if !b.bit()? {
                if !previous[c] { return None; }
                continue;
            }
            updated = true;
            let master = b.take(2)? * 3;
            for band in 0..self.bands {
                let exponent = b.take(4)?;
                let mantissa = b.take(4)?;
                let coord = if exponent == 15 { mantissa as f64 / 16.0 }
                            else { (mantissa + 16) as f64 / 32.0 };
                self.gain[c][band] = coord*8.0 / (1usize << (master + exponent)) as f64;
            }
        }
        if self.phase && updated {
            for i in 0..self.bands { self.inverse[i] = b.bit()?; }
        }
        Some(())
    }
}

struct Allocation {
    params: [usize;5],
    leak: [usize;2],
    spectra: Vec<Spectrum>,
}

impl Allocation {
    fn new(channels: usize) -> Allocation {
        let mut spectra = Vec::new();
        for _ in 0..channels+1 { spectra.push(Spectrum::new()); }
        Allocation { params: [0;5], leak: [0;2], spectra }
    }

    fn update(&mut self, b: &mut Bits<'_>, h: &Header, cpl: &Coupling, first: bool) -> Option<()> {
        let lo = if cpl.active { 0 } else { 1 };
        let channels = h.full + h.lfe as usize;
        let mut strategy = [0usize;7];
        let mut end = [0usize;7];
        // Re-entering coupling requires fresh common exponents, even if its
        // band range happens to match the last active block's range.
        if !cpl.active { self.spectra[0].end = 0; }
        for i in lo..h.full+1 { strategy[i] = b.take(2)?; }
        if h.lfe { strategy[channels] = b.take(1)?; end[channels] = 7; }
        end[0] = cpl.end;
        for i in 1..h.full+1 {
            end[i] = if cpl.member[i-1] { cpl.start }
                else if strategy[i] == 0 { self.spectra[i].end }
                else { 73 + b.take(6)?*3 };
        }
        for i in lo..channels+1 {
            if strategy[i] == 0 && first { return None; }
            let start = if i == 0 { cpl.start } else { 0 };
            self.spectra[i].exponents(b, strategy[i], start, end[i])?;
            if i > 0 && i <= h.full && strategy[i] != 0 { b.take(2)?; }
        }
        if b.bit()? {
            for i in 0..5 { self.params[i] = b.take(if i == 4 { 3 } else { 2 })?; }
        } else if first { return None; }
        if b.bit()? {
            let coarse = b.take(6)?;
            for i in lo..channels+1 { self.spectra[i].snr = [coarse, b.take(4)?, b.take(3)?]; }
        } else if first { return None; }
        if cpl.active {
            if b.bit()? { self.leak = [b.take(3)?, b.take(3)?]; }
            else if first { return None; }
        }
        if b.bit()? {
            let mut mode = [0usize;6];
            for i in lo..h.full+1 { mode[i] = b.take(2)?; }
            for i in lo..h.full+1 {
                if mode[i] == 3 || (mode[i] == 0 && first) { return None; }
                if mode[i] == 0 { continue; }
                self.spectra[i].delta.clear();
                if mode[i] == 1 {
                    let n = b.take(3)? + 1;
                    for _ in 0..n {
                        self.spectra[i].delta.push((b.take(5)?, b.take(4)?, b.take(3)?));
                    }
                }
            }
        }
        if b.bit()? {
            let bytes = b.take(9)?;
            skip(b, bytes*8)?;
        }
        for i in lo..channels+1 {
            let s = &mut self.spectra[i];
            ac3_alloc::allocate(&s.exps, &mut s.bap, s.start, s.end, h.rate_code,
                                self.params, s.snr, self.leak, &s.delta)?;
        }
        Some(())
    }
}

// The three grouped quantizers share pending digits across channels, but
// restart at each audio block. Other values are read directly from the stream.
struct Mantissas {
    pending: [usize;5],
    divisor: [usize;5],
}

impl Mantissas {
    fn read(&mut self, b: &mut Bits<'_>, bap: usize) -> Option<f64> {
        if bap > 15 { return None; }
        let width = WIDTH[bap];
        if bap >= 6 {
            let value = b.take(width)? as i32;
            let half = 1i32 << (width-1);
            let signed = if value >= half { value-2*half } else { value };
            return Some(signed as f64 / half as f64);
        }
        if bap == 0 { return Some(0.0); }
        let levels = [0usize,3,5,7,11,15][bap];
        let digit = if bap == 3 || bap == 5 { b.take(width)? } else {
            if self.divisor[bap] == 0 {
                self.divisor[bap] = if bap == 4 { levels } else { levels*levels };
                self.pending[bap] = b.take(width)?;
            }
            let factor = self.divisor[bap];
            let value = self.pending[bap]/factor;
            self.pending[bap] %= factor;
            self.divisor[bap] /= levels;
            value
        };
        if digit >= levels { return None; }
        Some((digit*2+1) as f64 / levels as f64 - 1.0)
    }
}

fn coefficient(s: &Spectrum, k: usize, value: f64, dither: bool, seed: &mut u32) -> f64 {
    let v = if s.bap[k] == 0 && dither {
        // The standard allows independent pseudo-random noise per channel.
        // Restart from this frame's CRC for reproducible random-access output.
        *seed = (*seed).wrapping_mul(1664525).wrapping_add(1013904223);
        ((*seed >> 16) as f64 / 32768.0 - 1.0)*ROOT_HALF
    } else { value };
    v / (1usize << s.exps[k]) as f64
}

fn q31(x: f64) -> i32 {
    if x >= 1.0 { i32::MAX } else if x <= -1.0 { i32::MIN } else { (x*2147483648.0) as i32 }
}

fn stereo(pcm: &[[f64;256];6], h: &Header, out: &mut Vec<(i32,i32)>) {
    // Lo/Ro: omit the effects-only channel. Normalize the sum by its maximum
    // absolute gain. AC-3 order is L [C] R [S or Ls Rs], followed by LFE.
    let rear = if h.mode == 4 || h.mode == 5 { h.surround*ROOT_HALF } else { h.surround };
    let divisor = 1.0 + h.center + rear;
    for k in 0..256 {
        if h.mode == 1 {
            let mono = q31(pcm[0][k]);
            out.push((mono,mono));
            continue;
        }
        let center = pcm[1][k] * h.center;
        let mut left = pcm[0][k] + center;
        let mut right = pcm[if h.mode & 1 != 0 { 2 } else { 1 }][k] + center;
        if h.mode >= 4 {
            left += pcm[if h.mode >= 6 { h.full-2 } else { h.full-1 }][k] * rear;
            right += pcm[h.full-1][k] * rear;
        }
        out.push((q31(left/divisor), q31(right/divisor)));
    }
}

pub struct Decoder {
    rate: usize,
    synth: Vec<Synth>,
}

impl Decoder {
    pub fn new(rate: usize, channels: usize) -> Option<Decoder> {
        if !RATES.contains(&rate) || channels == 0 || channels > 6 { return None; }
        let mut synth = Vec::new();
        for _ in 0..channels { synth.push(Synth::new()); }
        Some(Decoder { rate, synth })
    }

    pub fn reset(&mut self) {
        for channel in &mut self.synth { channel.reset(); }
    }

    pub fn decode(&mut self, raw: &[u8]) -> Option<Vec<(i32,i32)>> {
        let channels = self.synth.len();
        let mut b = Bits::new(raw);
        let h = header(&mut b, self.rate, channels)?;
        // At a minimum, reserve auxdatae, crcrsv and CRC2. If auxiliary data
        // exists, its 14-bit length immediately precedes those final 18 bits.
        let n = raw.len();
        let aux = u16::from_be_bytes([raw[n-4],raw[n-3]]) as usize;
        let reserved = if aux & 2 != 0 { 32 + (aux >> 2) } else { 18 };
        let mut seed = u16::from_be_bytes([raw[2],raw[3]]) as u32;
        let mut cpl = Coupling::new();
        let mut allocation = Allocation::new(channels);
        let mut rematrix = [false;4];
        let mut out = Vec::with_capacity(1536);
        for block in 0..6 {
            let mut switched = [false;6];
            let mut dither = [false;6];
            for c in 0..h.full { switched[c] = b.bit()?; }
            for c in 0..h.full { dither[c] = b.bit()?; }
            if b.bit()? { b.take(8)?; }
            if h.mode == 0 && b.bit()? { b.take(8)?; }
            cpl.update(&mut b, &h, block == 0)?;
            if h.mode == 2 {
                if b.bit()? {
                    for i in 0..4 { rematrix[i] = (!cpl.active || BANDS[i] < cpl.start) && b.bit()?; }
                } else if block == 0 { return None; }
            }
            allocation.update(&mut b, &h, &cpl, block == 0)?;
            let mut coeff = [[0.0;256];6];
            let mut grouped = Mantissas { pending: [0;5], divisor: [0;5] };
            let mut shared = [0.0;256];
            let mut have_shared = false;
            for c in 0..channels {
                let s = &allocation.spectra[c+1];
                for k in 0..s.end {
                    let v = grouped.read(&mut b, s.bap[k] as usize)?;
                    coeff[c][k] = coefficient(s, k, v, dither[c], &mut seed);
                }
                if c >= h.full || !cpl.member[c] { continue; }
                let common = &allocation.spectra[0];
                if !have_shared {
                    for k in cpl.start..cpl.end { shared[k] = grouped.read(&mut b, common.bap[k] as usize)?; }
                    have_shared = true;
                }
                for k in cpl.start..cpl.end {
                    let band = cpl.map[(k-cpl.start)/12];
                    let v = coefficient(common, k, shared[k], dither[c], &mut seed) * cpl.gain[c][band];
                    coeff[c][k] = if c == 1 && cpl.phase && cpl.inverse[band] { -v } else { v };
                }
            }
            if h.mode == 2 {
                let end = allocation.spectra[1].end.min(allocation.spectra[2].end);
                for band in 0..4 {
                    if rematrix[band] {
                        for k in BANDS[band]..BANDS[band+1].min(end) {
                            let sum = coeff[0][k];
                            let diff = coeff[1][k];
                            coeff[0][k] = sum+diff;
                            coeff[1][k] = sum-diff;
                        }
                    }
                }
            }
            if b.left() < reserved { return None; }
            let mut pcm = [[0.0;256];6];
            for c in 0..h.full { pcm[c] = self.synth[c].block(&coeff[c], switched[c])?; }
            stereo(&pcm, &h, &mut out);
        }
        Some(out)
    }
}
