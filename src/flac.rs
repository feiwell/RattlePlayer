// Native FLAC (RFC 9639). All samples stay signed until stereo reconstruction.
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use crate::{audio, read};

struct Bits {
    file: Option<File>,
    buf: Vec<u8>,
    sealed: bool,
    index: usize,
    end: usize,
    offset: usize,
    byte: u8,
    left: usize,
    header: bool,
    crc8: u8,
    crc16: u16,
    crc_table: [[u16;256];4],
    limit: usize,
}

// FLAC's frame CRC uses polynomial 0x8005, high bit first. Prepare the
// one-byte remainders once per stream instead of eight steps per input byte.
fn crc_table() -> [[u16;256];4] {
    let mut table = [[0u16;256];4];
    for i in 0..256 {
        let mut r = (i as u16) << 8;
        for _ in 0..8 {
            r = (r << 1) ^ if r & 32768 != 0 { 0x8005 } else { 0 };
        }
        table[0][i] = r;
    }
    // Row j embeds j trailing zero bytes. This lets four successive
    // contributions be evaluated independently on a buffered span.
    for j in 1..4 {
        for i in 0..256 {
            let r = table[j-1][i];
            table[j][i] = (r << 8) ^ table[0][(r >> 8) as usize];
        }
    }
    table
}

impl Bits {
    fn raw(&mut self) -> Option<u8> {
        if self.offset >= self.limit {
            return None;
        }
        if self.index == self.end {
            if self.sealed { return None; }
            self.end = match &mut self.file {
                Some(f) => f.read(&mut self.buf).ok()?,
                None => read(&mut self.buf),
            };
            self.index = 0;
            if self.end == 0 || self.end > self.buf.len() {
                return None;
            }
        }
        self.offset += 1;
        self.index += 1;
        Some(self.buf[self.index - 1])
    }

    fn metadata(&mut self, bytes: usize) -> Option<u64> {
        let mut value = 0u64;
        for _ in 0..bytes {
            value = (value << 8) | self.raw()? as u64;
        }
        Some(value)
    }

    fn next_byte(&mut self) -> Option<u8> {
        let b = self.raw()?;
        if self.header {
            self.crc8 ^= b;
            for _ in 0..8 {
                self.crc8 = (self.crc8 << 1) ^ if self.crc8 & 128 != 0 { 7 } else { 0 };
            }
        }
        let key = (self.crc16 >> 8) as u8 ^ b;
        self.crc16 = (self.crc16 << 8) ^ self.crc_table[0][key as usize];
        Some(b)
    }

    // end lies inside the already buffered frame payload and is exclusive.
    fn consume(&mut self, end: usize) {
        let mut crc = self.crc16;
        let mut i = self.index;
        let table = &self.crc_table;
        while i+4 <= end {
            crc = table[3][((crc >> 8) as u8 ^ self.buf[i]) as usize]
                ^ table[2][(crc as u8 ^ self.buf[i+1]) as usize]
                ^ table[1][self.buf[i+2] as usize] ^ table[0][self.buf[i+3] as usize];
            i += 4;
        }
        for &byte in &self.buf[i..end] {
            crc = (crc << 8) ^ table[0][((crc >> 8) as u8 ^ byte) as usize];
        }
        self.crc16 = crc;
        self.byte = self.buf[end-1];
        self.offset += end-self.index;
        self.index = end;
    }

    // MSB first. Caller widths are at most 33 (32-bit audio + side channel).
    fn take(&mut self, mut n: usize) -> Option<usize> {
        let mut value = 0;
        while n > 0 {
            if self.left == 0 {
                self.byte = self.next_byte()?;
                self.left = 8;
            }
            let k = n.min(self.left);
            self.left -= k;
            value = (value << k) | (((self.byte as usize) >> self.left) & ((1usize << k) - 1));
            n -= k;
        }
        Some(value)
    }

    fn signed(&mut self, n: usize) -> Option<i64> {
        if n == 0 { return Some(0); }
        let v = self.take(n)? as i64;
        let sign = 1i64 << (n - 1);
        Some((v ^ sign) - sign)
    }

    fn unary(&mut self, maximum: usize) -> Option<usize> {
        let mut zeros = 0;
        loop {
            if self.left == 0 {
                self.byte = self.next_byte()?;
                self.left = 8;
            }
            let remaining = self.byte << (8 - self.left);
            let run = (remaining.leading_zeros() as usize).min(self.left);
            zeros += run;
            if zeros > maximum { return None; }
            self.left -= run;
            if self.left > 0 {
                self.left -= 1;
                return Some(zeros);
            }
        }
    }

    // FLAC's UTF-8-like integer has up to seven bytes and is not Unicode.
    fn number(&mut self) -> Option<usize> {
        let first = self.next_byte()?;
        let length = (!first).leading_zeros() as usize;
        if length == 0 { return Some(first as usize); }
        if length == 1 || length > 7 { return None; }
        let mut v = (first as usize) & (0x7f >> length);
        for _ in 1..length {
            let b = self.next_byte()?;
            if b & 0xc0 != 0x80 { return None; }
            v = (v << 6) | (b & 63) as usize;
        }
        let min_bits = if length == 2 { 7 } else { 5 * length - 4 };
        if v < (1usize << min_bits) { None } else { Some(v) }
    }

    // Decode common Rice codes in a left-aligned window. Peeking into the
    // next partition or the frame footer must not include it in the CRC.
    #[inline(never)]
    fn rice(&mut self, out: &mut [i64], k: usize) -> Option<()> {
        let mask = (1u64 << k)-1;
        let mut pos = 0;
        while pos < out.len() {
            let stop = self.end.min(self.index + self.limit.saturating_sub(self.offset));
            let mut next = self.index;
            let mut bits = self.left;
            let mut window = if bits == 0 { 0 } else { (self.byte as u64) << (64-bits) };
            while pos < out.len() {
                if bits < 32 {
                    if next+4 > stop { break; }
                    let bytes = [self.buf[next], self.buf[next+1], self.buf[next+2], self.buf[next+3]];
                    window |= (u32::from_be_bytes(bytes) as u64) << (32-bits);
                    next += 4;
                    bits += 32;
                }
                let q = window.leading_zeros() as usize;
                let n = q+1+k;
                if n > bits { break; }
                let folded = ((q as u64) << k) | ((window >> (64-n)) & mask);
                if folded >= 0xffffffff { return None; }
                out[pos] = (folded >> 1) as i64 ^ -((folded & 1) as i64);
                pos += 1;
                window <<= n;
                bits -= n;
            }

            // Commit only the bytes from which we consumed at least one bit.
            // A partial final byte is already checksummed when read.
            let end = next-bits/8;
            if end > self.index { self.consume(end); }
            self.left = bits%8;
            if pos != out.len() {
                // Long unary prefixes and refills retain the bounded reader.
                let q = self.unary(0xffffffffusize >> k)?;
                let folded = ((q << k) | self.take(k)?) as i64;
                if folded == 0xffffffff { return None; }
                out[pos] = (folded >> 1) ^ -(folded & 1);
                pos += 1;
            }
        }
        Some(())
    }

    fn residuals(&mut self, out: &mut [i64], order: usize) -> Option<()> {
        let width = match self.take(2)? {
            0 => 4,
            1 => 5,
            _ => return None,
        };
        let parts = 1usize << self.take(4)?;
        let span = out.len() / parts;
        if span <= order || out.len() % parts != 0 { return None; }
        for p in 0..parts {
            let k = self.take(width)?;
            let partition = &mut out[(p * span).max(order)..(p + 1) * span];
            if k == (1usize << width) - 1 {
                let bits = self.take(5)?;
                for value in partition {
                    *value = self.signed(bits)?;
                }
            } else {
                self.rice(partition,k)?;
            }
        }
        Some(())
    }

    fn verbatim16(&mut self, out: &mut [i64]) -> Option<()> {
        let mut pos = 0;
        while pos < out.len() {
            let bytes = (self.end-self.index).min(self.limit.saturating_sub(self.offset));
            let n = (bytes/2).min(out.len()-pos);
            if n == 0 {
                // An input refill may split one sample between two buffers.
                out[pos] = self.signed(16)?;
                pos += 1;
            } else {
                let end = self.index+n*2;
                let src = &self.buf[self.index..end];
                for i in 0..n {
                    out[pos+i] = i16::from_be_bytes([src[2*i],src[2*i+1]]) as i64;
                }
                self.consume(end);
                pos += n;
            }
        }
        Some(())
    }

    fn channel(&mut self, out: &mut [i64], width: usize) -> Option<()> {
        if self.take(1)? != 0 { return None; }
        let kind = self.take(6)?;
        let wasted = if self.take(1)? == 0 { 0 } else { self.unary(width - 1)? + 1 };
        if wasted >= width { return None; }
        let bits = width - wasted;
        if kind == 0 {
            let constant = self.signed(bits)? << wasted;
            for v in out { *v = constant; }
            return Some(());
        }
        if kind == 1 {
            if width == 16 && wasted == 0 && self.left == 0 { return self.verbatim16(out); }
            for v in out { *v = self.signed(bits)? << wasted; }
            return Some(());
        }
        let mut coeff = [0i64; 32];
        let mut shift = 0;
        let order = if kind >= 32 { kind - 31 } else if kind >= 8 && kind <= 12 {
            kind - 8
        } else { return None; };
        if order >= out.len() { return None; }
        for v in &mut out[..order] { *v = self.signed(bits)?; }
        if kind >= 32 {
            let precision = self.take(4)? + 1;
            shift = self.take(5)?;
            if precision > 15 || shift > 15 { return None; }
            for c in &mut coeff[..order] { *c = self.signed(precision)?; }
        } else {
            // Coefficients of 1 - (1 - z^-1)^order, newest sample first.
            let fixed = [[0i64,0,0,0], [1,0,0,0], [2,-1,0,0], [3,-3,1,0], [4,-6,4,-1]];
            coeff[..4].copy_from_slice(&fixed[order]);
        }
        self.residuals(out, order)?;
        restore(out,&coeff,order,shift,1i64 << (bits-1))?;
        if wasted != 0 {
            for v in out { *v <<= wasted; }
        }
        Some(())
    }
}

// At most 32 products of signed 33-bit samples and 15-bit taps. Check each
// reconstructed value before it can enter the next sample's prediction.
#[inline(never)]
fn restore(out: &mut [i64], coeff: &[i64;32], order: usize, shift: usize, bound: i64) -> Option<()> {
    // Keep short histories in registers. Fixed predictors and LPC of the
    // same order can share the loop; the latter also has a right shift.
    if order == 0 {
        for &sample in out.iter() {
            if sample < -bound || sample >= bound { return None; }
        }
    } else if order == 1 {
        let mut a = out[0];
        let tap = coeff[0];
        for sample in &mut out[1..] {
            let v = ((a*tap) >> shift) + *sample;
            if v < -bound || v >= bound { return None; }
            *sample = v;
            a = v;
        }
    } else if order <= 4 {
        let mut a = out[order-1];
        let mut b = out[order-2];
        let mut c = if order > 2 { out[order-3] } else { 0 };
        let mut d = if order > 3 { out[order-4] } else { 0 };
        for sample in &mut out[order..] {
            let sum = match order {
                2 => a*coeff[0]+b*coeff[1],
                3 => a*coeff[0]+b*coeff[1]+c*coeff[2],
                _ => a*coeff[0]+b*coeff[1]+c*coeff[2]+d*coeff[3],
            };
            let v = (sum >> shift) + *sample;
            if v < -bound || v >= bound { return None; }
            *sample = v;
            d = c;
            c = b;
            b = a;
            a = v;
        }
    } else {
        for i in order..out.len() {
            let mut sum = 0i64;
            for j in 0..order { sum += out[i-1-j]*coeff[j]; }
            let v = (sum >> shift)+out[i];
            if v < -bound || v >= bound { return None; }
            out[i] = v;
        }
    }
    Some(())
}

pub struct Decoder {
    bits: Bits,
    pub rate: usize,
    pub frames: usize,
    channels: usize,
    depth: usize,
    min_block: usize,
    max_block: usize,
    variable: Option<bool>,
    origin: usize,
    points: Vec<(usize, usize)>,
    start: usize,
    used: usize,
    left: Vec<i64>,
    right: Vec<i64>,
}

impl Decoder {
    // The caller has consumed the four-byte fLaC marker, nothing else.
    pub fn open(file: Option<File>) -> Option<Decoder> {
        let mut buf = Vec::new();
        buf.resize(8192,0);
        let mut b = Bits { file, buf, sealed: false, index: 0, end: 0, offset: 4,
            byte: 0, left: 0, header: false, crc8: 0, crc16: 0, crc_table: crc_table(),
            limit: 64 * 1024 * 1024 };
        let mut tag = b.raw()?;
        if tag & 127 != 0 || b.metadata(3)? != 34 { return None; }
        let min_block = b.metadata(2)? as usize;
        let max_block = b.metadata(2)? as usize;
        if min_block < 16 || min_block > max_block { return None; }
        b.metadata(6)?;
        let info = b.metadata(8)?;
        let rate = (info >> 44) as usize;
        let channels = ((info >> 41) & 7) as usize + 1;
        let depth = ((info >> 36) & 31) as usize + 1;
        let frames = (info & 0xfffffffff) as usize;
        if !audio::supported_rate(rate) || channels > 2 || depth < 4 || frames == 0 || frames > 0xffffffff {
            return None;
        }
        // Skip the optional whole-stream MD5. Each frame has its own CRC.
        b.metadata(8)?;
        b.metadata(8)?;
        let mut points = Vec::new();
        points.push((0usize, 0usize));
        let mut table = false;
        let mut blocks = 1;
        while tag & 128 == 0 {
            if blocks >= 4096 { return None; }
            blocks += 1;
            tag = b.raw()?;
            let kind = tag & 127;
            let size = b.metadata(3)? as usize;
            if kind == 0 || kind == 127 { return None; }
            if kind == 3 {
                if table || size % 18 != 0 { return None; }
                table = true;
                for _ in 0..size / 18 {
                    let sample = b.metadata(8)?;
                    let offset = b.metadata(8)?;
                    b.metadata(2)?;
                    let last = points[points.len() - 1];
                    if sample < frames as u64 && sample > last.0 as u64 && offset > last.1 as u64
                        && offset < (1u64 << 60) && points.len() < 65536 {
                        points.push((sample as usize, offset as usize));
                    }
                }
            } else {
                for _ in 0..size { b.raw()?; }
            }
        }
        let origin = b.offset;
        Some(Decoder { bits: b, rate, frames, channels, depth, min_block, max_block,
            variable: None, origin, points, start: 0, used: 0, left: Vec::new(), right: Vec::new() })
    }

    fn header(&mut self) -> Option<(usize,usize,usize)> {
        let b = &mut self.bits;
        let offset = b.offset;
        b.limit = offset + 0xffffff;
        b.header = true;
        b.crc8 = 0;
        b.crc16 = 0;
        if b.take(15)? != 0x7ffc { return None; }
        let variable = b.take(1)? != 0;
        if let Some(old) = self.variable {
            if variable != old { return None; }
        }
        self.variable = Some(variable);
        let block_code = b.take(4)?;
        let rate_code = b.take(4)?;
        let assignment = b.take(4)?;
        let depth = [self.depth, 8, 12, 0, 16, 20, 24, 32][b.take(3)?];
        if depth != self.depth || b.take(1)? != 0 || assignment > 10
            || (assignment < 8 && assignment + 1 != self.channels)
            || (assignment >= 8 && self.channels != 2) { return None; }
        let number = b.number()?;
        if !variable && number > 0x7fffffff { return None; }
        let sample = if variable { number } else { number * self.max_block };
        let n = match block_code {
            0 => return None,
            1 => 192,
            6 => b.take(8)? + 1,
            7 => b.take(16)? + 1,
            c => if c < 6 { 576usize << (c - 2) } else { 256usize << (c - 8) },
        };
        let rate = match rate_code {
            12 => b.take(8)? * 1000,
            13 => b.take(16)?,
            14 => b.take(16)? * 10,
            15 => return None,
            c => [self.rate,88200,176400,192000,8000,16000,22050,24000,32000,44100,48000,96000][c],
        };
        let last = sample + n == self.frames;
        if rate != self.rate || sample + n > self.frames
            || n > self.max_block || (!last && (n < self.min_block || (!variable && n != self.max_block))) {
            return None;
        }
        b.header = false;
        if b.next_byte()? != b.crc8 { return None; }
        Some((sample,n,assignment))
    }

    fn frame(&mut self) -> Option<()> {
        let offset = self.bits.offset;
        let (sample,n,assignment) = self.header()?;
        if sample != self.start + self.left.len() { return None; }
        let b = &mut self.bits;
        let depth = self.depth;
        self.left.resize(n, 0);
        self.right.resize(n, 0);
        b.channel(&mut self.left, depth + (assignment == 9) as usize)?;
        if self.channels == 2 {
            b.channel(&mut self.right, depth + (assignment == 8 || assignment == 10) as usize)?;
        }
        let pad = b.left;
        if b.take(pad)? != 0 || b.metadata(2)? != b.crc16 as u64 { return None; }
        // Retain the input precision until the consumer selects S16 or Q31.
        // Independent samples already fit depth: signed() reads exactly the
        // encoded width, and restore() checks each prediction before it can
        // be used. Side-channel reconstruction needs its own range check.
        if assignment == 0 {
            self.right.copy_from_slice(&self.left);
        } else if assignment >= 8 {
            let bound = 1i64 << (depth - 1);
            for i in 0..n {
                let a = self.left[i];
                let z = self.right[i];
                let (l, r) = match assignment {
                    8 => (a, a - z),
                    9 => (a + z, z),
                    _ => (a + ((z + (z & 1)) >> 1), a - (z >> 1)),
                };
                if l < -bound || l >= bound || r < -bound || r >= bound { return None; }
                self.left[i] = l;
                self.right[i] = r;
            }
        }
        self.start = sample;
        self.used = 0;
        if self.points.len() < 65536 && sample >= self.points[self.points.len()-1].0 + self.rate {
            self.points.push((sample, offset - self.origin));
        }
        Some(())
    }

    fn available(&mut self, requested: usize) -> Option<usize> {
        if self.used == self.left.len() { self.frame()?; }
        Some(requested.min(self.left.len()-self.used))
    }

    pub fn exact_s16(&self) -> bool { self.rate == 48000 && self.depth <= 16 }

    // A worker may not refill, touch stdin, or read across a tentative
    // boundary. Use the same header, sample, predictor and CRC checks.
    fn span(&self, data: &[u8], start: usize) -> Decoder {
        let bits = Bits { file: None, buf: data.to_vec(), sealed: true, index: 0, end: data.len(),
            offset: 0, byte: 0, left: 0, header: false, crc8: 0, crc16: 0,
            crc_table: self.bits.crc_table, limit: data.len() };
        let mut points = Vec::new();
        points.push((start,0));
        Decoder { bits, rate: self.rate, frames: self.frames, channels: self.channels, depth: self.depth,
            min_block: self.min_block, max_block: self.max_block, variable: self.variable,
            origin: 0, points, start, used: 0, left: Vec::new(), right: Vec::new() }
    }

    fn boundary(&self, from: usize) -> Option<(usize,usize)> {
        let buf = &self.bits.buf[..self.bits.end];
        let mut attempts = 0;
        for i in from..buf.len().saturating_sub(1) {
            if buf[i] == 255 && buf[i+1] == 248 {
                if attempts == 8 { break; }
                attempts += 1;
                let mut probe = self.span(&buf[i..buf.len().min(i+16)],0);
                if let Some((sample,_,_)) = probe.header() { return Some((i,sample)); }
            }
        }
        None
    }

    fn complete_span(&mut self, dst: &mut [u8]) -> bool {
        self.decode_s16(dst).is_some() && self.used == self.left.len()
            && self.bits.index == self.bits.end && self.bits.left == 0
    }

    // Only consume a group after every proposed span has been fully
    // validated, including its ending byte and sample positions. Keep a
    // bounded unread buffer intact in case any tentative boundary fails.
    fn boundaries(&mut self, limits: &mut [(usize,usize)], fir: bool) -> Option<()> {
        if self.variable != Some(false) || self.bits.left != 0 || self.bits.file.is_none()
            || limits.len() < 2 { return None; }
        let first = self.start + self.left.len();
        let minimum = if fir { 32000 } else { 96000 };
        if self.frames-first < minimum { return None; }
        let b = &mut self.bits;
        let capacity = if fir { 1536*1024 } else { 1024*1024 };
        // A path may refer to a FIFO or /dev/stdin. A speculative read
        // there could block after every declared sample is already buffered.
        if b.buf.len() != capacity {
            b.file.as_mut()?.seek(SeekFrom::Current(0)).ok()?;
            b.buf.resize(capacity,0);
        }
        b.buf.copy_within(b.index..b.end,0);
        b.end -= b.index;
        b.index = 0;
        let n = b.file.as_mut()?.read(&mut b.buf[b.end..]).ok()?;
        if n > b.buf.len()-b.end { return None; }
        b.end += n;
        let end = b.end;
        if end < 512 || (!fir && end < 131072) { return None; }
        // A short file read may indicate the final group. Verify the
        // actual encoded length and sample count in every worker.
        let last = fir && end < capacity && self.frames-first <= 1048576;
        let slack = if fir { (end/8).min(65536) } else { 65536 };
        let mut step = (if last { end } else { end-slack })/(limits.len()-1);
        limits[0] = (0,first);
        'split: loop {
            for i in 1..limits.len() {
                let (at,sample) = if last && i+1 == limits.len() { (end,self.frames) }
                    else { self.boundary(i*step)? };
                if at <= limits[i-1].0 || sample <= limits[i-1].1 { return None; }
                // Low-entropy material can hold many seconds in a few
                // KiB. Try shorter spans without growing the Q31 cap.
                if sample-first > 1048576 {
                    if !fir || step < 2 { return None; }
                    step /= 2;
                    continue 'split;
                }
                limits[i] = (at,sample);
            }
            return Some(());
        }
    }

    // Long, fixed-block, noninteractive files only. Header matches are
    // hints. Failure leaves the same unread input for serial decoding.
    pub fn batch_s16(&mut self, pcm: &mut Vec<u8>) -> Option<()> {
        if !self.exact_s16() { return None; }
        let mut limits = [(0usize,0usize);5];
        self.boundaries(&mut limits,false)?;
        let first = limits[0].1;
        let (bytes,stop) = limits[4];
        let pending = (self.left.len()-self.used)*4;
        pcm.resize(pending+(stop-first)*4,0);
        let mut tail = &mut pcm[pending..];
        let mut jobs = Vec::new();
        for i in 0..4 {
            let (at,sample) = limits[i];
            let (end,next) = limits[i+1];
            let decoder = self.span(&self.bits.buf[at..end],sample);
            let (dst,rest) = tail.split_at_mut((next-sample)*4);
            tail = rest;
            jobs.push((decoder,dst,false));
        }
        let (main,others) = jobs.split_at_mut(1);
        std::thread::scope(|scope| {
            for job in others {
                let handle = std::thread::Builder::new().spawn_scoped(scope, move || {
                    job.2 = job.0.complete_span(job.1);
                });
                if handle.is_err() { return; }
            }
            let job = &mut main[0];
            job.2 = job.0.complete_span(job.1);
        });
        if !jobs.iter().all(|job| job.2) { return None; }
        drop(jobs);
        self.decode_s16(&mut pcm[..pending])?;
        self.bits.index += bytes;
        self.bits.offset += bytes;
        self.start = stop;
        self.left.clear();
        self.right.clear();
        self.used = 0;
        Some(())
    }

    pub fn can_resample_file(&self) -> bool {
        self.bits.file.is_some() && self.rate != 48000 && self.rate >= 32000
            && self.frames >= self.rate*2
    }

    // Each lane decodes complete FLAC frames and filters only packets
    // whose entire 64-tap support is inside its own Q31 slice. At most
    // two packets straddle each boundary. Do those after the join,
    // using both neighbors' original samples without extra padding.
    pub fn batch_fir(&mut self, filter: &audio::Filter, pos: usize, tail: &mut [(i32,i32);audio_window::OVERLAP],
                     input: &mut Vec<(i32,i32)>, pcm: &mut Vec<u8>) -> Option<usize> {
        use audio_window::{LEFT,RIGHT,OVERLAP,MAX_OUTPUT};
        const LANES: usize = 10;
        let block = filter.block;
        if !self.can_resample_file() || block < OVERLAP || pos < LEFT || pos%block != 0
            || audio_window::output_frames(block,self.rate)? != MAX_OUTPUT
            || pos+RIGHT != self.start+self.used { return None; }
        let mut limits = [(0usize,0usize);LANES+1];
        self.boundaries(&mut limits,true)?;
        let (bytes,stop) = limits[LANES];
        let start = pos-LEFT;
        let count = (stop-pos-RIGHT)/block;
        let packet = MAX_OUTPUT*4;
        if count < LANES { return None; }
        // Leave slack for small changes in the encoded bytes per frame.
        // A larger group never needs the previous scratch contents.
        let samples = stop-start;
        if input.capacity() < samples { *input = Vec::with_capacity(samples+samples/8); }
        input.resize(samples,(0,0));
        input[..OVERLAP].copy_from_slice(tail);
        // Samples read ahead by the ordinary decoder, still at full
        // precision. Do not consume them until the whole group succeeds.
        let shift = 32-self.depth;
        for i in self.used..self.left.len() {
            input[self.start+i-start] = ((self.left[i] << shift) as i32,(self.right[i] << shift) as i32);
        }
        let len = count*packet;
        if pcm.capacity() < len { *pcm = Vec::with_capacity(len+len/8); }
        pcm.resize(len,0);
        let mut gaps = [(0usize,0usize);LANES];
        let mut jobs = Vec::with_capacity(LANES);
        let mut src = &mut input[..];
        let mut dst = &mut pcm[..];
        let mut previous = 0;
        for i in 0..LANES {
            let (at,sample) = limits[i];
            let (end,next) = limits[i+1];
            let low = if i == 0 { start } else { sample };
            let first = (low-start+block-1)/block;
            let last = (next-start-OVERLAP)/block;
            if first > last || first < previous { return None; }
            gaps[i] = (previous,first);
            let (samples,rest) = src.split_at_mut(next-low);
            src = rest;
            let (target,rest) = dst.split_at_mut((last-previous)*packet);
            dst = rest;
            let decoder = self.span(&[],sample);
            let data = &self.bits.buf[at..end];
            jobs.push(FirPart { decoder, data, samples, skip: sample-low, offset: start+first*block-low,
                                 out: &mut target[(first-previous)*packet..], ok: false });
            previous = last;
        }
        let (main,others) = jobs.split_at_mut(1);
        std::thread::scope(|scope| {
            for job in others {
                let handle = std::thread::Builder::new().spawn_scoped(scope, move || job.run(filter));
                if handle.is_err() { return; }
            }
            main[0].run(filter);
        });
        if !jobs.iter().all(|job| job.ok) { return None; }
        drop(jobs);
        for (first,last) in gaps {
            if !filter_packets(filter,self.rate,&input[first*block..],&mut pcm[first*packet..last*packet]) {
                return None;
            }
        }
        // Retain the unconsumed suffix, shorter than one packet. No seek
        // and no untrusted SEEKTABLE entry is needed on serial fallback.
        let position = pos + count*block;
        self.left.clear();
        self.right.clear();
        for &(l,r) in &input[count*block+OVERLAP..] {
            self.left.push((l as i64) >> shift);
            self.right.push((r as i64) >> shift);
        }
        tail.copy_from_slice(&input[count*block..count*block+OVERLAP]);
        self.bits.index += bytes;
        self.bits.offset += bytes;
        self.start = position+RIGHT;
        self.used = 0;
        Some(position)
    }

    // No resampling and no discarded precision. Each frame still passes all
    // bitstream, predictor, channel and CRC checks before its first output.
    pub fn decode_s16(&mut self, out: &mut [u8]) -> Option<()> {
        if !self.exact_s16() || out.len()%4 != 0 { return None; }
        let shift = 16-self.depth;
        let mut p = 0;
        while p < out.len() {
            let n = self.available((out.len()-p)/4)?;
            let left = &self.left[self.used..self.used+n];
            let right = &self.right[self.used..self.used+n];
            let dst = &mut out[p..p+4*n];
            for i in 0..n {
                let a = ((left[i] << shift) as i16).to_le_bytes();
                let b = ((right[i] << shift) as i16).to_le_bytes();
                dst[4*i] = a[0];
                dst[4*i+1] = a[1];
                dst[4*i+2] = b[0];
                dst[4*i+3] = b[1];
            }
            self.used += n;
            p += n*4;
        }
        Some(())
    }

    pub fn decode(&mut self, out: &mut [(i32, i32)]) -> bool {
        let shift = 32-self.depth;
        let mut p = 0;
        while p < out.len() {
            let n = match self.available(out.len()-p) { Some(n) => n, None => return false };
            let left = &self.left[self.used..self.used+n];
            let right = &self.right[self.used..self.used+n];
            for i in 0..n { out[p+i] = ((left[i] << shift) as i32,(right[i] << shift) as i32); }
            self.used += n;
            p += n;
        }
        true
    }

    pub fn seek(&mut self, target: usize) -> bool {
        if target == self.frames { return true; }
        // Both STREAMINFO parsing and the rolling index keep a (0, 0)
        // sentinel and strictly increasing sample numbers. Find the last
        // checkpoint at or before the target, including an exact match.
        let mut low = 0;
        let mut high = self.points.len();
        while high - low > 1 {
            let mid = low + (high - low) / 2;
            if self.points[mid].0 <= target {
                low = mid;
            } else {
                high = mid;
            }
        }
        let best = self.points[low];
        if target < self.start || best.0 > self.start + self.left.len() {
            let offset = self.origin + best.1;
            let b = &mut self.bits;
            if let Some(file) = &mut b.file {
                if file.seek(SeekFrom::Start(offset as u64)).is_err() { return false; }
            } else { return false; }
            b.left = 0;
            b.index = 0;
            b.end = 0;
            b.offset = offset;
            self.left.clear();
            self.start = best.0;
        }
        while target >= self.start + self.left.len() {
            if self.frame().is_none() { return false; }
        }
        self.used = target - self.start;
        true
    }
}

fn filter_packets(filter: &audio::Filter, rate: usize, input: &[(i32,i32)], out: &mut [u8]) -> bool {
    for (i,packet) in out.chunks_mut(audio_window::MAX_OUTPUT*4).enumerate() {
        if filter.convert(&input[i*filter.block..],filter.block,rate,packet) != packet.len() {
            return false;
        }
    }
    true
}

struct FirPart<'a> {
    decoder: Decoder,
    data: &'a [u8],
    samples: &'a mut [(i32,i32)],
    skip: usize,
    offset: usize,
    out: &'a mut [u8],
    ok: bool,
}

impl FirPart<'_> {
    fn run(&mut self, filter: &audio::Filter) {
        let d = &mut self.decoder;
        d.bits.buf.extend_from_slice(self.data);
        d.bits.end = self.data.len();
        self.ok = d.decode(&mut self.samples[self.skip..]) && d.used == d.left.len()
            && d.bits.index == d.bits.end && d.bits.left == 0
            && filter_packets(filter,d.rate,&self.samples[self.offset..],self.out);
    }
}
