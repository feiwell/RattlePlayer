// Native MPEG-1 Layer III framing and playback. File mode keeps a compact
// seek index and a read window, not a second copy of the entire track.
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use crate::{layer3, read};
use crate::synthesis::Synth;

const MAX_BYTES: usize = 128 * 1024 * 1024;
const RATES: [usize;3] = [44100,48000,32000];
const KBPS: [usize;16] = [0,32,40,48,56,64,80,96,112,128,160,192,224,256,320,0];
const FRAME: usize = 1152;

struct Input {
    file: Option<File>,
    cache: Vec<u8>,
    origin: usize,
    size: usize,
}

impl Input {
    fn open(mut file: Option<File>, prefix: &[u8]) -> Option<Input> {
        let mut cache = Vec::new();
        let size = if let Some(f) = &mut file {
            let size = f.seek(SeekFrom::End(0)).ok()?;
            if size > MAX_BYTES as u64 { return None; }
            size as usize
        } else {
            // stdin has no seek or length, while the shared resampler needs a
            // precise end frame. Bound the compressed spool before appending.
            cache.extend_from_slice(prefix);
            let mut chunk = [0u8;16384];
            loop {
                let n = read(&mut chunk);
                if n == 0 { break; }
                if n > chunk.len() || n > MAX_BYTES - cache.len() { return None; }
                cache.extend_from_slice(&chunk[..n]);
            }
            cache.len()
        };
        Some(Input { file, cache, origin: 0, size })
    }

    fn bytes(&mut self, pos: usize, len: usize) -> Option<&[u8]> {
        if pos > self.size || len > self.size - pos { return None; }
        if pos < self.origin || pos + len > self.origin + self.cache.len() {
            // Look behind across the read boundary for the 511-byte reservoir.
            self.origin = pos.saturating_sub(4096);
            let count = (self.size - self.origin).min(65536);
            if pos + len > self.origin + count { return None; }
            self.cache.resize(count, 0);
            let file = self.file.as_mut()?;
            file.seek(SeekFrom::Start(self.origin as u64)).ok()?;
            file.read_exact(&mut self.cache).ok()?;
        }
        let offset = pos - self.origin;
        Some(&self.cache[offset..offset+len])
    }
}

fn audio_start(input: &mut Input) -> Option<usize> {
    if input.bytes(0,3)? != b"ID3" { return Some(0); }
    let tag = input.bytes(0,10)?;
    if tag[3] < 2 || tag[3] > 4 { return None; }
    let mut length = 0;
    for &b in &tag[6..10] {
        if b >= 128 { return None; }
        length = (length << 7) | b as usize;
    }
    let footer = if tag[3] == 4 && tag[5] & 16 != 0 { 10 } else { 0 };
    Some(10 + length + footer)
}

// MPEG Layer III protects the final 16 header bits and side information,
// not the main audio payload. The stored CRC occupies bytes 4 and 5.
fn crc_ok(h: &[u8]) -> bool {
    let mut crc = 0xffffu16;
    for i in 2..h.len() {
        if i != 4 && i != 5 {
            crc ^= (h[i] as u16) << 8;
            for _ in 0..8 {
                crc = (crc << 1) ^ if crc & 0x8000 != 0 { 0x8005 } else { 0 };
            }
        }
    }
    crc == u16::from_be_bytes([h[4], h[5]])
}

// Xing counts are optional. Use actual frame boundaries for CBR and VBR.
fn trims(tag: &[u8]) -> (usize,usize) {
    if tag.len() < 8 { return (0,0); }
    let mut offset = 8;
    for i in 0..4 {
        if tag[7] & (1 << i) != 0 { offset += [4,4,100,4][i]; }
    }
    if tag.len() < offset + 24 { return (0,0); }
    let name = &tag[offset..offset+4];
    if name != b"LAME" && name != b"Lavc" && name != b"Lavf" { return (0,0); }
    let a = tag[offset+21] as usize;
    let b = tag[offset+22] as usize;
    let c = tag[offset+23] as usize;
    let delay = (a << 4) | (b >> 4);
    let padding = ((b & 15) << 8) | c;
    // Synthesis has 529 samples of latency in addition to the encoder delay.
    if padding < 529 { (0,0) } else { (delay + 529, padding - 529) }
}

pub struct Decoder {
    pub rate: usize,
    pub frames: usize,
    rate_index: usize,
    header: usize,
    input: Input,
    // (frame start, main-data start). CRC presence can vary between frames.
    offsets: Vec<(u32,u32)>,
    delay: usize,
    next: usize,
    used: usize,
    powers: Vec<f64>,
    prefixes: Vec<layer3::PrefixRow>,
    synth: [Synth;2],
    pcm: [(i32,i32);FRAME],
}

impl Decoder {
    pub fn open(file: Option<File>, prefix: &[u8]) -> Option<Decoder> {
        let mut input = Input::open(file, prefix)?;
        let mut pos = audio_start(&mut input)?;
        let mut end = input.size;
        if end >= 128 && input.bytes(end-128,3)? == b"TAG" { end -= 128; }
        let mut offsets = Vec::new();
        let mut rate_index = 0;
        let mut header = 0;
        let mut trim = (0,0);
        let mut first = true;
        while pos < end {
            if end - pos < 4 { return None; }
            let h = input.bytes(pos,4)?;
            // Version 1, layer III. Intensity stereo is not supported.
            if h[0] != 255 || h[1] & 0xfe != 0xfa || (h[3] & 0xd0) == 0x50 { return None; }
            let crc = if h[1] & 1 == 0 { 2 } else { 0 };
            let ri = ((h[2] >> 2) & 3) as usize;
            let kbps = KBPS[(h[2] >> 4) as usize];
            if ri == 3 || kbps == 0 { return None; }
            let length = 144000 * kbps / RATES[ri] + ((h[2] >> 1) & 1) as usize;
            let overhead = if h[3] >> 6 == 3 { 21 } else { 36 };
            if length < overhead + crc + 4 || length > end - pos { return None; }
            if crc != 0 && !crc_ok(input.bytes(pos, overhead + crc)?) { return None; }
            if first {
                first = false;
                header = overhead;
                rate_index = ri;
                // Some encoders keep Xing at the unprotected frame offset.
                let raw = input.bytes(pos+header, length-header)?;
                let tag = if &raw[..4] == b"Xing" || &raw[..4] == b"Info" { raw } else { &raw[crc..] };
                if &tag[..4] == b"Xing" || &tag[..4] == b"Info" {
                    trim = trims(tag);
                    pos += length;
                    continue;
                }
            } else if ri != rate_index || overhead != header { return None; }
            offsets.push((pos as u32, (pos + overhead + crc) as u32));
            pos += length;
        }
        if offsets.is_empty() { return None; }
        let total = offsets.len() * FRAME;
        offsets.push((end as u32, end as u32));
        if trim.0 + trim.1 >= total { trim = (0,0); }
        Some(Decoder {
            rate: RATES[rate_index], frames: total - trim.0 - trim.1, rate_index, header,
            input, offsets, delay: trim.0, next: 0, used: FRAME + trim.0,
            powers: layer3::powers(), prefixes: layer3::prefixes(),
            synth: [Synth::new(), Synth::new()], pcm: [(0,0);FRAME],
        })
    }

    pub fn can_split(&self) -> bool {
        self.input.file.is_some() && self.frames >= 2*self.rate
    }

    // The coordinator retains the file and its complete frame index. Each
    // worker reuses its own tables, synthesis state and bounded input window.
    pub fn worker(&self) -> Decoder {
        Decoder {
            rate: self.rate, frames: 0, rate_index: self.rate_index, header: self.header,
            input: Input { file: None, cache: Vec::new(), origin: 0, size: 0 },
            offsets: Vec::new(), delay: 0, next: 0, used: 0,
            powers: self.powers.to_vec(), prefixes: self.prefixes.to_vec(),
            synth: [Synth::new(),Synth::new()], pcm: [(0,0);FRAME],
        }
    }

    // [start,stop) already includes any FIR look-behind and look-ahead.
    // Seek one full MP3 frame back for synthesis. Nine further payloads
    // cover main_data_begin <= 511 even at 32 kbps / 48 kHz with stereo CRC
    // (96 - 38 = 58 bytes minimum). Never include the Xing frame as audio.
    pub fn stage(&mut self, part: &mut Decoder, start: usize, stop: usize) -> Option<()> {
        if start >= stop || stop > self.frames || part.rate != self.rate { return None; }
        let sample = start+self.delay;
        let first = (sample/FRAME).saturating_sub(10);
        let last = (stop+self.delay+FRAME-1)/FRAME;
        let origin = self.offsets.get(first)?.0 as usize;
        let end = self.offsets.get(last)?.0 as usize;
        if end <= origin || end-origin > 192*1024 { return None; }
        let file = self.input.file.as_mut()?;
        let input = &mut part.input;
        input.cache.resize(end-origin,0);
        file.seek(SeekFrom::Start(origin as u64)).ok()?;
        file.read_exact(&mut input.cache).ok()?;
        input.origin = origin;
        input.size = end;
        part.offsets.clear();
        part.offsets.extend_from_slice(&self.offsets[first..=last]);
        part.frames = (last-first)*FRAME;
        if !part.seek(sample-first*FRAME) { return None; }
        Some(())
    }

    fn frame(&mut self, index: usize) -> Option<()> {
        if index + 1 >= self.offsets.len() { return None; }
        let start = self.offsets[index].0 as usize;
        let main = self.offsets[index].1 as usize;
        let end = self.offsets[index+1].0 as usize;
        let h = self.input.bytes(start, main - start)?;
        let ms = h[3] & 0xe0 == 0x60;
        let info = &h[h.len() - (self.header - 4)..];
        let back = (info[0] as usize) * 2 + (info[1] >> 7) as usize;
        let mut side = [0u8;32];
        side[..self.header-4].copy_from_slice(info);
        // Rebuild the reservoir from preceding payloads only, never headers.
        // This also works for random access without decoding unrelated audio.
        let mut payload = [0u8;2048];
        let mut missing = back;
        let mut prev = index;
        while missing > 0 {
            if prev == 0 { return None; }
            prev -= 1;
            let boundary = self.offsets[prev+1].0 as usize;
            let n = missing.min(boundary - self.offsets[prev].1 as usize);
            payload[missing-n..missing].copy_from_slice(self.input.bytes(boundary-n,n)?);
            missing -= n;
        }
        let n = end - main;
        payload[back..back+n].copy_from_slice(self.input.bytes(main,n)?);
        layer3::decode(&side[..self.header-4], &payload[..back+n], self.rate_index, ms,
                       &self.powers, &self.prefixes, &mut self.synth, &mut self.pcm)
    }

    pub fn decode(&mut self, out: &mut [(i32,i32)]) -> bool {
        let mut written = 0;
        while written < out.len() {
            while self.used >= FRAME {
                let index = self.next;
                if self.frame(index).is_none() { return false; }
                self.next += 1;
                self.used -= FRAME;
            }
            let n = (FRAME-self.used).min(out.len()-written);
            out[written..written+n].copy_from_slice(&self.pcm[self.used..self.used+n]);
            written += n;
            self.used += n;
        }
        true
    }

    pub fn seek(&mut self, target: usize) -> bool {
        if target > self.frames { return false; }
        // One complete frame supplies both the prior IMDCT overlap and the
        // last 16 subband slots of polyphase history. The FIR pre-roll is
        // requested separately by Track, in source-frame units.
        let absolute = target + self.delay;
        self.next = (absolute / FRAME).saturating_sub(1);
        self.used = FRAME + absolute - self.next * FRAME;
        for channel in &mut self.synth { channel.reset(); }
        true
    }
}
