// With no file, keep the original stdin -> raw PCM interface.
use crate::{control, flac, mp3, read, video, write};
use crate::audio::{Filter, Format};
use audio_window::{MAX_INPUT, MAX_OUTPUT, OVERLAP};
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};

#[path = "pcm_file.rs"]
mod pcm_file;

fn fill(source: &mut Option<File>, mut buf: &mut [u8]) -> bool {
    if let Some(file) = source {
        return file.read_exact(buf).is_ok();
    }
    while !buf.is_empty() {
        let n = read(buf);
        if n == 0 || n > buf.len() {
            return false;
        }
        buf = buf.split_at_mut(n).1;
    }
    true
}

pub fn emit(mut buf: &[u8]) -> bool {
    while !buf.is_empty() {
        let n = write(buf);
        if n == 0 || n > buf.len() {
            return false;
        }
        buf = buf.split_at(n).1;
    }
    true
}

fn skip(source: &mut Option<File>, mut size: usize) -> bool {
    let mut scratch = [0u8; 4096];
    while size > 0 {
        let n = size.min(4096);
        if !fill(source, &mut scratch[..n]) {
            return false;
        }
        size -= n;
    }
    true
}

enum Source {
    Wave(Option<File>, usize, Format),
    Flac(Box<flac::Decoder>),
    Mp3(Box<mp3::Decoder>),
    Video(video::Sound),
}

pub struct Track {
    source: Source,
    filter: Filter,
    pub rate: usize,
    pub frames: usize,
    pub position: usize,
    tail: Option<[(i32, i32); OVERLAP]>,
}

impl Track {
    // Position is in source frames. Seek only to exact resampler phase boundaries.
    pub fn seek(&mut self, target: usize) -> bool {
        let (pos, start) = match audio_window::seek(self.frames, target, self.filter.quantum, self.rate) {
            Some(pair) => pair,
            None => return false,
        };
        let ok = match &mut self.source {
            Source::Wave(Some(file), offset, format) => {
                match audio_window::byte_offset(*offset, start, format.stride) {
                    Some(at) => file.seek(SeekFrom::Start(at as u64)).is_ok(),
                    None => false,
                }
            }
            Source::Wave(None, _, _) => false,
            Source::Flac(decoder) => decoder.seek(start),
            Source::Mp3(decoder) => decoder.seek(start),
            Source::Video(sound) => sound.seek(start),
        };
        if ok {
            self.position = pos;
            self.tail = None;
        }
        ok
    }

    // Blocks end at phase zero except the last. Zero means no block available.
    pub fn render(&mut self, output: &mut [u8]) -> usize {
        if output.len() < MAX_OUTPUT * 4 { return 0; }
        let (count, begin, end) = match audio_window::window(self.frames, self.position,
                self.filter.block, self.rate, self.tail.is_some()) {
            Some(window) => window,
            None => return 0,
        };
        if let Source::Wave(file, _, format) = &mut self.source {
            if self.rate == 48000 && format.width == 2 {
                if format.stride != 2 && format.stride != 4 { return 0; }
                let n = match audio_window::bytes(begin, end, format.stride) {
                    Some(n) => n,
                    None => return 0,
                };
                if !fill(file, &mut output[..n]) { return 0; }
                if format.stride == 2 && !duplicate_mono(output, n) { return 0; }
                self.position += count;
                return count * 4;
            }
        }
        if let Source::Flac(decoder) = &mut self.source {
            if decoder.exact_s16() {
                if decoder.decode_s16(&mut output[..count*4]).is_none() { return 0; }
                self.position += count;
                return count*4;
            }
        }
        // A full 96 kHz block plus FIR history and lookahead, at most 8 bytes/frame.
        let mut input = [(0i32, 0i32); MAX_INPUT];
        if let Some(tail) = self.tail {
            input[..OVERLAP].copy_from_slice(&tail);
        }
        let ok = match &mut self.source {
            Source::Wave(file, _, format) => {
                let mut raw = [0u8; MAX_INPUT * 8];
                let bytes = match audio_window::bytes(begin, end, format.stride) {
                    Some(n) => n,
                    None => return 0,
                };
                fill(file, &mut raw[..bytes]) && format.decode(&raw[..bytes], &mut input[begin..end])
            }
            Source::Flac(decoder) => decoder.decode(&mut input[begin..end]),
            Source::Mp3(decoder) => decoder.decode(&mut input[begin..end]),
            Source::Video(sound) => sound.decode(&mut input[begin..end]),
        };
        if !ok { return 0; }
        if self.rate != 48000 {
            // Extend endpoints only at actual file boundaries, never between blocks.
            if self.tail.is_none() {
                for i in 0..begin {
                    input[i] = input[begin];
                }
            }
            for i in end..count + OVERLAP {
                input[i] = input[end - 1];
            }
            let mut tail = [(0i32, 0i32); OVERLAP];
            tail.copy_from_slice(&input[count..count + OVERLAP]);
            self.tail = Some(tail);
        }
        self.position += count;
        self.filter.convert(&input, count, self.rate, output)
    }
}

pub fn play_video(sound: video::Sound, rate: usize, frames: usize) -> bool {
    play(Source::Video(sound), rate, frames, true)
}

fn play(source: Source, rate: usize, frames: usize, interactive: bool) -> bool {
    let filter = match Filter::new(rate) { Some(f) => f, None => return false };
    let mut track = Track { source, rate, frames, filter, position: 0, tail: None };
    if interactive { return control::play(&mut track); }
    let mut buf = [0u8; MAX_OUTPUT * 4];
    if rate != 48000 && frames >= rate*2 {
        if let Source::Wave(Some(_),_,_) = &track.source {
            let n = track.render(&mut buf);
            if n == 0 || !emit(&buf[..n]) { return false; }
            match pcm_file::run(&mut track) {
                Some(false) => return false,
                None => if !track.seek(track.position) { return false; },
                Some(true) => (),
            }
        }
    }
    if let Source::Flac(d) = &track.source {
        if d.can_resample_file() && !copy_flac_fir(&mut track) { return false; }
    }
    if let Source::Mp3(d) = &track.source {
        if d.can_split() {
            // Keep first audio latency independent of the batch size.
            let n = track.render(&mut buf);
            if n == 0 || !emit(&buf[..n]) { return false; }
            if let Some(ok) = copy_mp3(&mut track) { return ok; }
            // A failed group emitted no bytes. Restore bit reservoir,
            // synthesis and FIR history at the first uncommitted packet.
            if !track.seek(track.position) { return false; }
        }
    }
    while track.position < track.frames {
        let n = track.render(&mut buf);
        if n == 0 || !emit(&buf[..n]) { return false; }
    }
    true
}

// File mode only. A group contains up to six consecutive spans of 160
// 20-ms packets. Keep device controls and stdin on the streaming path.
struct Mp3Part {
    track: Track,
    out: Vec<u8>,
    ok: bool,
}

impl Mp3Part {
    fn render(&mut self) {
        let mut bytes = 0;
        for buf in self.out.chunks_mut(MAX_OUTPUT*4) {
            let n = self.track.render(buf);
            if n == 0 { return; }
            bytes += n;
        }
        self.out.truncate(bytes);
        self.ok = true;
    }
}

fn copy_mp3(track: &mut Track) -> Option<bool> {
    let Source::Mp3(decoder) = &mut track.source else { return None; };
    let mut jobs = Vec::new();
    let rate = track.rate;
    let frames = track.frames;
    let block = track.filter.block;
    for _ in 0..6 {
        let source = Source::Mp3(Box::new(decoder.worker()));
        let worker = Track { source, rate, frames, filter: Filter::new(rate)?, position: 0, tail: None };
        jobs.push(Mp3Part { track: worker, out: Vec::new(), ok: false });
    }
    while track.position < frames {
        let packets = (frames-track.position+block-1)/block;
        let span = ((packets+jobs.len()-1)/jobs.len()).min(160);
        let mut next = track.position;
        let mut count = 0;
        for job in &mut jobs {
            if next == frames { break; }
            let end = frames.min(next+span*block);
            let (_,start) = audio_window::seek(frames,next,track.filter.quantum,rate)?;
            let stop = if rate == 48000 { end } else { frames.min(end+audio_window::RIGHT) };
            let Source::Mp3(worker) = &mut job.track.source else { return None; };
            decoder.stage(worker,start,stop)?;
            job.track.position = next;
            job.track.tail = None;
            job.ok = false;
            job.out.resize(((end-next+block-1)/block)*MAX_OUTPUT*4,0);
            next = end;
            count += 1;
        }
        let active = &mut jobs[..count];
        let (main,others) = active.split_at_mut(1);
        std::thread::scope(|scope| {
            for job in others {
                let handle = std::thread::Builder::new().spawn_scoped(scope, move || job.render());
                if handle.is_err() { return; }
            }
            main[0].render();
        });
        // Validate the entire group first. On a refusal or a bad frame
        // serial replay preserves exactly the original complete-packet prefix.
        if !active.iter().all(|job| job.ok) { return None; }
        for job in active {
            for part in job.out.chunks(MAX_OUTPUT*4*8) {
                if !emit(part) { return Some(false); }
            }
        }
        track.position = next;
    }
    Some(true)
}

// Expand from the end: a store may overlap its own input but never an
// earlier block. The remaining prefix is handled by the scalar implementation.
fn duplicate_mono(buf: &mut [u8], bytes: usize) -> bool {
    #[cfg(feature = "simd")]
    let bytes = {
        use std::simd::{simd_swizzle, u8x16, u8x32};
        if bytes%2 != 0 || bytes > buf.len()/2 { return false; }
        let mut n = bytes;
        while n >= 16 {
            n -= 16;
            let mono = u8x16::from_slice(&buf[n..]);
            let stereo: u8x32 = simd_swizzle!(mono, [
                0,1,0,1, 2,3,2,3, 4,5,4,5, 6,7,6,7,
                8,9,8,9, 10,11,10,11, 12,13,12,13, 14,15,14,15
            ]);
            stereo.copy_to_slice(&mut buf[2*n..]);
        }
        n
    };
    mono_pcm::expand(buf, bytes)
}

// Batch file output only. Pipes and control packets retain 20 ms granularity.
fn copy_pcm16(file: &mut File, stride: usize, mut frames: usize) -> bool {
    if stride != 2 && stride != 4 { return false; }
    // Eight packets keep two writes below a 64 KiB pipe's capacity.
    let mut buf = [0u8; MAX_OUTPUT * 4 * 8];
    let mut batch = MAX_OUTPUT;
    while frames > 0 {
        let count = frames.min(batch);
        let bytes = count * stride;
        let mut used = 0;
        while used < bytes {
            let n = file.read(&mut buf[used..bytes]).unwrap_or(0);
            if n == 0 || n > bytes - used { break; }
            used += n;
        }
        // On truncation emit only blocks the normal render loop would complete.
        let block = MAX_OUTPUT * stride;
        let valid = if used == bytes { used } else { used - used % block };
        if stride == 2 && !duplicate_mono(&mut buf, valid) { return false; }
        if !emit(&buf[..valid / stride * 4]) || used != bytes { return false; }
        frames -= count;
        // The first write still follows a single packet on slow media.
        batch = buf.len() / 4;
    }
    true
}

// Emit the first packet immediately. While the next group is built, the
// writer sees only a complete, previously validated group. On a refused
// writer this thread drains the same bytes after the join. Any incomplete
// decode stays buffered for the ordinary render loop to retry in order.
fn copy_flac_fir(track: &mut Track) -> bool {
    let mut first = [0u8;MAX_OUTPUT*4];
    let n = track.render(&mut first);
    if n == 0 || !emit(&first[..n]) { return false; }
    let (Source::Flac(decoder),Some(tail)) = (&mut track.source,&mut track.tail) else { return true; };
    let mut input = Vec::new();
    let mut pcm = Vec::new();
    let mut ready = Vec::new();
    loop {
        let mut sent = None;
        let write_group = || ready.chunks(MAX_OUTPUT*4*8).all(|part| emit(part));
        let end = std::thread::scope(|scope| {
            if !ready.is_empty() {
                let _ = std::thread::Builder::new().spawn_scoped(scope, || {
                    sent = Some(write_group());
                });
            }
            decoder.batch_fir(&track.filter,track.position,tail,&mut input,&mut pcm)
        });
        if !sent.unwrap_or_else(write_group) { return false; }
        let Some(stop) = end else { return true; };
        track.position = stop;
        std::mem::swap(&mut pcm,&mut ready);
    }
}

fn copy_flac16(decoder: &mut flac::Decoder) -> bool {
    let mut batch = Vec::new();
    let mut buf = [0u8; MAX_OUTPUT*4];
    let mut frames = decoder.frames;
    let mut parallel = true;
    while frames > 0 {
        let mut tail = 0;
        if parallel && frames != decoder.frames {
            if decoder.batch_s16(&mut batch).is_some() {
                // Only emit complete packets before trying the next frame,
                // just as the serial reader does if a later CRC fails.
                tail = batch.len()%buf.len();
                let full = batch.len()-tail;
                for part in batch[..full].chunks(MAX_OUTPUT*4*8) {
                    if !emit(part) { return false; }
                }
                frames -= full/4;
                buf[..tail].copy_from_slice(&batch[full..]);
            } else { parallel = false; }
        }
        let n = MAX_OUTPUT.min(frames);
        if decoder.decode_s16(&mut buf[tail..n*4]).is_none() || !emit(&buf[..n*4]) { return false; }
        frames -= n;
    }
    true
}

fn stream(mut source: Option<File>, interactive: bool) -> bool {
    let mut h = [0u8; 12];
    if !fill(&mut source, &mut h[..4]) { return false; }
    if &h[..3] == b"ID3" || (h[0] == 255 && h[1] & 0xfe == 0xfa) {
        let decoder = match mp3::Decoder::open(source, &h[..4]) {
            Some(d) => d,
            None => return false,
        };
        let rate = decoder.rate;
        let frames = decoder.frames;
        return play(Source::Mp3(Box::new(decoder)), rate, frames, interactive);
    }
    if &h[..4] == b"fLaC" {
        let file = source.is_some();
        let mut decoder = match flac::Decoder::open(source) {
            Some(d) => d,
            None => return false,
        };
        let rate = decoder.rate;
        let frames = decoder.frames;
        if file && !interactive && decoder.exact_s16() && frames >= 96000 {
            return copy_flac16(&mut decoder);
        }
        return play(Source::Flac(Box::new(decoder)), rate, frames, interactive);
    }
    if &h[..4] != b"RIFF" || !fill(&mut source, &mut h[4..]) || &h[8..] != b"WAVE" {
        return false;
    }
    let total = u32::from_le_bytes([h[4], h[5], h[6], h[7]]) as usize;
    if total < 4 {
        return false;
    }
    let mut left = total - 4;
    let mut encoding = None;
    let mut rate = 0;
    while left >= 8 {
        if !fill(&mut source, &mut h[..8]) {
            return false;
        }
        left -= 8;
        let size = u32::from_le_bytes([h[4], h[5], h[6], h[7]]) as usize;
        let data = &h[..4] == b"data";
        let (offset, pad, after) = match wave_layout::chunk(total, left, size, data) {
            Some(bounds) => bounds,
            None => return false,
        };
        left = after;
        if &h[..4] == b"fmt " {
            let mut f = [0u8; 40];
            let n = size.min(f.len());
            if encoding.is_some() || size < 16 || !fill(&mut source, &mut f[..n]) {
                return false;
            }
            let (hz, width, stride, float) = match wave_layout::format(&f[..n], size) {
                Some(values) => values,
                None => return false,
            };
            encoding = Some(Format { width, stride, float });
            rate = hz;
            if !skip(&mut source, size - n + pad) { return false; }
        } else if data {
            let fmt = match encoding {
                Some(fmt) => fmt,
                None => return false,
            };
            let frames = match wave_layout::frames(size, fmt.stride) {
                Some(n) => n,
                None => return false,
            };
            if !interactive && rate == 48000 && fmt.width == 2 {
                if let Some(file) = &mut source {
                    return copy_pcm16(file, fmt.stride, frames);
                }
            }
            return play(Source::Wave(source, offset, fmt), rate, frames, interactive);
        } else if !skip(&mut source, size + pad) {
            return false;
        }
    }
    false
}

pub fn run() -> bool {
    let mut args = std::env::args();
    let _ = args.next();
    match args.next() {
        None => stream(None, false),
        Some(mode) => {
            let interactive = mode.as_str() == "--control";
            let probe = mode.as_str() == "--probe";
            let pictures = mode.as_str() == "--frames";
            let tracks = mode.as_str() == "--tracks";
            let movie = probe || pictures || tracks || mode.as_str() == "--video";
            if !interactive && !movie && mode.as_str() != "--file" {
                return false;
            }
            let path = match args.next() {
                Some(path) => path,
                None => return false,
            };
            let mut selected = 0usize;
            if let Some(id) = args.next() {
                if !movie || tracks || args.next().is_some() { return false; }
                selected = match control_packet::track_id(id.as_str().as_bytes()) {
                    Some(n) => n,
                    None => return false,
                };
            }
            match File::open(path.as_str()) {
                Ok(file) => if movie { video::open(file, probe, pictures, tracks, selected).unwrap_or(false) }
                            else { stream(Some(file), interactive) },
                Err(_) => false,
            }
        }
    }
}
