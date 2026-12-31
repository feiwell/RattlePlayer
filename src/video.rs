// Independent samples use local file ranges. AVC/HEVC have a separate frame
// channel so its variable-sized compressed samples never enter the PCM pipe.
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use crate::{aac, ac3, audio, avc, avi, hevc, isobmff, mkv, wave};
use crate::frame_cache::{FrameCache, Reservation};
use crate::sdr_preview;

pub struct Picture {
    pub pts: usize,
    pub offset: usize,
    pub size: usize,
}

pub struct Chunk {
    pub offset: usize,
    pub size: usize,
}

pub struct Movie {
    pub width: usize,
    pub height: usize,
    pub codec: usize,
    pub rate: usize,
    pub channels: usize,
    pub scale: usize,
    pub duration: usize,
    pub pictures: Vec<Picture>,
    // Coded samples stay in decode order. Map display rows to decode rows for B frames.
    pub order: Vec<usize>,
    pub audio: Vec<Chunk>,
    pub config: Vec<u8>, // avcC or hvcC
    pub color: crate::video_color::Fields,
    // Optional display aspect ratio, plus left/top/right/bottom crop in
    // visible luma pixels. Raw frame requests always return full planes.
    pub display: Option<(usize,usize)>,
    pub crop: [usize;4],
    pub sync: Vec<usize>,
    pub aac: bool,
    pub ac3: bool,
    pub priming: usize,
    pub audio_delay: usize,
    pub audio_frames: usize,
}

impl Movie {
    pub fn empty() -> Movie {
        Movie { width: 0, height: 0, codec: 0, rate: 48000, channels: 0,
            scale: 0, duration: 0, pictures: Vec::new(), order: Vec::new(), audio: Vec::new(),
            config: Vec::new(), color: [None; 4], display: None, crop: [0;4],
            sync: Vec::new(), aac: false, ac3: false,
            priming: 0, audio_delay: 0, audio_frames: 0 }
    }
}

pub fn read_at(file: &mut File, offset: usize, buf: &mut [u8]) -> Option<()> {
    file.seek(SeekFrom::Start(offset as u64)).ok()?;
    file.read_exact(buf).ok()
}

fn validate(m: &Movie, length: usize) -> Option<usize> {
    if m.width == 0 || m.width > 4096 || m.height == 0 || m.height > 2160
        || m.codec < 1 || m.codec > 6
        || m.pictures.is_empty() || m.pictures.len() > 500000 || m.pictures[0].pts != 0
        || m.channels > (if m.ac3 { 6 } else { 2 }) || m.audio.len() > 500000 || !audio::supported_rate(m.rate)
        || (m.channels == 0) != m.audio.is_empty() { return None; }
    let frames = movie_bounds::frames(m.duration, m.scale, m.rate)?;
    if !m.order.is_empty() && (m.codec < 5 || m.order.len() != m.pictures.len()) { return None; }
    let mut prev = 0;
    for i in 0..m.pictures.len() {
        let decode = if m.order.is_empty() { i } else { m.order[i] };
        if decode >= m.pictures.len() { return None; }
        let p = &m.pictures[decode];
        if i == 0 && p.pts != 0 { return None; }
        if !movie_bounds::picture(p.offset, p.size, length, p.pts, prev, m.duration) { return None; }
        if (m.codec == 3 || m.codec == 4) && p.size != ((m.width * 3 + 3) / 4) * 4 * m.height {
            return None;
        }
        prev = p.pts + 1;
    }
    for a in &m.audio {
        if !movie_bounds::audio(a.offset, a.size, length, m.channels, m.aac || m.ac3) { return None; }
    }
    if (m.aac || m.ac3)
        && !movie_bounds::compressed(m.audio.len(), m.priming, m.audio_frames, m.ac3) { return None; }
    if m.codec >= 5 {
        if m.width % 2 != 0 || m.height % 2 != 0
            || !cue_search::ordered(&m.sync, m.pictures.len()) { return None; }
    }
    Some(frames)
}

// RPV1 (PCM/none), RPV2 (AAC), RPV3 (AC-3): header <4sIIIIIIQQ>, then <QQI> and the existing
// --control stream. --probe stops at the header for the playlist scanner.
fn send(m: &Movie, probe: bool) -> bool {
    let tag = if m.ac3 { b"RPV3" } else if m.aac { b"RPV2" } else { b"RPV1" };
    if !wave::emit(tag) { return false; }
    for x in [m.width, m.height, m.codec, m.rate, m.channels, m.pictures.len()] {
        if !wave::emit(&(x as u32).to_le_bytes()) { return false; }
    }
    if !wave::emit(&(m.scale as u64).to_le_bytes()) || !wave::emit(&(m.duration as u64).to_le_bytes()) {
        return false;
    }
    if probe { return true; }
    let mut block = [0u8; 20 * 256];
    let mut n = 0;
    for i in 0..m.pictures.len() {
        let p = &m.pictures[if m.order.is_empty() { i } else { m.order[i] }];
        block[n..n+8].copy_from_slice(&(p.pts as u64).to_le_bytes());
        block[n+8..n+16].copy_from_slice(&(p.offset as u64).to_le_bytes());
        block[n+16..n+20].copy_from_slice(&(p.size as u32).to_le_bytes());
        n += 20;
        if n == block.len() {
            if !wave::emit(&block) { return false; }
            n = 0;
        }
    }
    wave::emit(&block[..n])
}

// Prefix sums let a seek jump directly to an interleaved PCM chunk. Source
// time is bounded by the video track; a short or absent soundtrack is silence.
pub struct Sound {
    file: File,
    chunks: Vec<Chunk>,
    ends: Vec<usize>,
    format: audio::Format,
    index: usize,
    pos: usize,
    compressed: Option<Box<CompressedTrack>>,
    // All offsets are in source frames, before FIR conversion. A late track
    // needs silence on every seek into the lead-in, not only when first opened.
    delay: usize,
    silence: usize,
    pcm_skip: usize,
}

enum Codec {
    Aac(Box<aac::Decoder>),
    Ac3(Box<ac3::Decoder>),
}

// Edit/codec offsets are in source samples. Rebuild the preceding overlap
// on random access before handing anything to the FIR.
struct CompressedTrack {
    decoder: Codec,
    unit: usize,
    priming: usize,
    audible: usize,
    position: usize,
    next: usize,
    buffer: Vec<(i32, i32)>,
}

impl CompressedTrack {
    fn seek(&mut self, pos: usize) -> bool {
        self.position = pos;
        self.next = ((pos + self.priming) / self.unit).saturating_sub(2);
        self.buffer.clear();
        match &mut self.decoder {
            Codec::Aac(a) => a.reset(),
            Codec::Ac3(a) => a.reset(),
        }
        true
    }

    fn pull(&mut self, file: &mut File, chunks: &[Chunk], out: &mut [(i32, i32)]) -> Option<()> {
        let mut raw = [0u8; 8192];
        let mut written = 0;
        while written < out.len() && self.position < self.audible {
            let index = self.position + self.priming;
            while self.next <= index/self.unit {
                if self.next >= chunks.len() { return None; }
                let packet = &chunks[self.next];
                read_at(file, packet.offset, &mut raw[..packet.size])?;
                self.buffer = match &mut self.decoder {
                    Codec::Aac(a) => a.decode(&raw[..packet.size])?,
                    Codec::Ac3(a) => a.decode(&raw[..packet.size])?,
                };
                if self.buffer.len() != self.unit { return None; }
                self.next += 1;
            }
            let at = index % self.unit;
            let n = (out.len()-written).min(self.unit-at).min(self.audible-self.position);
            out[written..written+n].copy_from_slice(&self.buffer[at..at+n]);
            self.position += n;
            written += n;
        }
        for pair in &mut out[written..] { *pair = (0, 0); }
        Some(())
    }
}

impl Sound {
    pub fn seek(&mut self, frame: usize) -> bool {
        self.silence = self.delay.saturating_sub(frame);
        let frame = frame.saturating_sub(self.delay);
        if let Some(track) = &mut self.compressed { return track.seek(frame); }
        let sample = match frame.checked_add(self.pcm_skip) {
            Some(value) => value,
            None => return false,
        };
        self.pos = match audio_window::byte_offset(0, sample, self.format.stride) {
            Some(value) => value,
            None => return false,
        };
        self.index = cue_search::upper_bound(&self.ends, self.pos);
        true
    }

    pub fn decode(&mut self, out: &mut [(i32, i32)]) -> bool {
        let quiet = self.silence.min(out.len());
        for pair in &mut out[..quiet] { *pair = (0, 0); }
        self.silence -= quiet;
        if quiet == out.len() { return true; }
        let out = &mut out[quiet..];
        if let Some(track) = &mut self.compressed {
            return track.pull(&mut self.file, &self.chunks, out).is_some();
        }
        let mut bytes = [0u8; 8192];
        let len = out.len() * self.format.stride;
        if len > bytes.len() { return false; }
        let mut n = 0;
        while n < len && self.index < self.chunks.len() {
            let block = &self.chunks[self.index];
            let remaining = self.ends[self.index] - self.pos;
            let count = remaining.min(len - n);
            let offset = block.offset + (block.size - remaining);
            if read_at(&mut self.file, offset, &mut bytes[n..n+count]).is_none() { return false; }
            self.pos += count;
            n += count;
            if count == remaining { self.index += 1; }
        }
        self.format.decode(&bytes[..len], out)
    }
}

enum VideoDecoder {
    Avc(avc::Decoder),
    Hevc(hevc::Decoder),
}

impl VideoDecoder {
    fn new(m: &Movie) -> Option<VideoDecoder> {
        match m.codec {
            5 => Some(VideoDecoder::Avc(avc::Decoder::new(&m.config, m.width, m.height)?)),
            6 | 7 => Some(VideoDecoder::Hevc(hevc::Decoder::new(&m.config, m.width, m.height)?)),
            _ => None,
        }
    }

    fn decode(&mut self, bytes: &[u8], out: Vec<u8>) -> Option<Vec<u8>> {
        match self {
            VideoDecoder::Avc(d) => d.decode(bytes,out),
            VideoDecoder::Hevc(d) => d.decode(bytes,out),
        }
    }
}

// A CRA can precede pictures in decode order that are shown *before* it.
// Seeking to one of those pictures must rebuild from the preceding GOP.
fn seek_key(m: &Movie, target: usize) -> Option<usize> {
    let lo = cue_search::upper_bound(&m.sync, target);
    if lo == 0 { return None; }
    let mut key = m.sync[lo-1];
    if m.codec >= 6 && m.pictures[target].pts < m.pictures[key].pts {
        if lo < 2 { return None; }
        key = m.sync[lo-2];
        if m.pictures[target].pts < m.pictures[key].pts { return None; }
    }
    Some(key)
}

fn reply(command: u32, data: &[u8]) -> Option<()> {
    let header = control_packet::frame_header(command, data.len())?;
    if !wave::emit(&header) || !wave::emit(data) { return None; }
    Some(())
}

fn decode_frame(decoder: &mut VideoDecoder, packet: &[u8], mut out: Vec<u8>, bytes: usize)
        -> Option<Vec<u8>> {
    if let VideoDecoder::Avc(_) = decoder { out.clear(); }
    if out.capacity() < bytes { out = Vec::with_capacity(bytes); }
    let pixels = decoder.decode(packet,out)?;
    if pixels.len() == bytes { Some(pixels) } else { None }
}

// --frames FILE: each LE u32 requests one display index, 0xffffffff quits.
// Bit 30 opts into decoding at most one future coded frame while writing
// the current reply. Echo the original command. Never emit extra frames.
const LOOK_AHEAD: u32 = 1 << 30;
const RGB_LINES: u32 = 1 << 29;
// Reply <index,byte_count> then tightly packed I420 or yuv420p10le planes. A backward
// seek or crossing a sync point reconstructs the reference chain from the IDR.
fn serve(file: &mut File, m: &Movie, mut decoder: VideoDecoder) -> Option<bool> {
    let mut next = 0;
    let mut origin = 0;
    let mut packet = Vec::new();
    let (bytes, slots) = frame_layout::layout(m.width, m.height, m.codec, !m.order.is_empty())?;
    let mut cache = FrameCache::new(slots);
    let (fields, (idc, x, y)) = match &decoder {
        VideoDecoder::Hevc(d) => d.prefix(),
        VideoDecoder::Avc(d) => d.prefix(),
    };
    let color = color_rules::resolve(fields, m.color);
    let preview = if m.codec == 7 { sdr_preview::Matrix::new(color) } else { None };
    let send_frame = |command: u32, pixels: &[u8]| -> Option<()> {
        if command & RGB_LINES == 0 { return reply(command,pixels); }
        let matrix = preview.as_ref()?;
        let header = control_packet::frame_header(command,pixels.len())?;
        if !wave::emit(&header) { return None; }
        matrix.send(pixels,m.width,m.height)
    };
    let mut out = Vec::new();
    // Only the immediate successor can own the single next-reply buffer.
    // The reorder cache may be full of later reference pictures at UHD.
    let mut pending: Option<(usize,Vec<u8>)> = None;
    loop {
        let mut command = [0u8; 4];
        let mut n = 0;
        while n < 4 {
            let got = crate::read(&mut command[n..]);
            if got == 0 { return Some(n == 0); }
            n += got;
        }
        let id = u32::from_le_bytes(command);
        let display = id as usize;
        if display == 0xffffffff { return Some(true); }
        // The old four-byte colour query and the extended presentation
        // query do not advance the decoder or change the raw frame layout.
        // 0xfffffffb probes overlapping decode. 0xfffffffa additionally
        // supports optional RGB lines. Older cores reject an unknown query
        // before any picture is due, allowing a fresh legacy connection.
        if display == 0xfffffffe || display == 0xfffffffc || display == 0xfffffffb || display == 0xfffffffa {
            let mut metadata = [0u8; 36];
            metadata[..4].copy_from_slice(&color);
            let size = if display != 0xfffffffe {
                let (num, den) = display_ratio::resolve(m.width, m.height, m.crop, m.display, idc, x, y)?;
                metadata[4..12].copy_from_slice(&(num as u64).to_le_bytes());
                metadata[12..20].copy_from_slice(&(den as u64).to_le_bytes());
                for i in 0..4 {
                    metadata[20+4*i..24+4*i].copy_from_slice(&(m.crop[i] as u32).to_le_bytes());
                }
                36
            } else { 4 };
            reply(id, &metadata[..size])?;
            continue;
        }
        if id & RGB_LINES != 0 && preview.is_none() { return None; }
        let display = (id & !(LOOK_AHEAD|RGB_LINES)) as usize;
        if display >= m.pictures.len() { return None; }
        let target = if m.order.is_empty() { display } else { m.order[display] };
        let key = seek_key(m,target)?;
        let now = m.pictures[target].pts;
        let ahead = id & LOOK_AHEAD != 0 && display+1 < m.pictures.len();
        if !ahead {
            if let Some(pixels) = cache.get(target) {
                send_frame(id,pixels)?;
                continue;
            }
        }
        let ready = pending.take().and_then(|(index,frame)| {
            if index == target { Some(frame) } else { None }
        });
        let pixels = if let Some(hit) = ready.or_else(|| cache.take(target)) {
            hit
        } else {
            if next > target || next < key || origin > key {
                cache.clear();
                decoder = VideoDecoder::new(m)?;
                origin = key;
                next = key;
            }
            loop {
                let entry = &m.pictures[next];
                packet.resize(entry.size, 0u8);
                read_at(file, entry.offset, &mut packet)?;
                // A random access starting at CRA lacks the references needed
                // by its RASL pictures. They must not enter the DPB or be sent.
                if entry.pts < m.pictures[origin].pts {
                    if let VideoDecoder::Hevc(d) = &decoder {
                        if d.is_rasl(&packet)? {
                            if next == target { return None; }
                            next += 1;
                            continue;
                        }
                    }
                }
                let pixels = decode_frame(&mut decoder,&packet,out,bytes)?;
                next += 1;
                if next-1 == target {
                    out = Vec::new();
                    break pixels;
                }
                out = cache.keep(next-1, entry.pts, now, pixels);
            }
        };
        let mut sent = None;
        if ahead && next < m.pictures.len() && m.pictures[next].pts > now
            && m.pictures[next].pts >= m.pictures[origin].pts {
            let immediate = if m.order.is_empty() { display+1 } else { m.order[display+1] };
            if let Some(plan) = cache.reserve(now,next,immediate) {
                let direct = match plan {
                    Reservation::Slot(buf) => {
                        if buf.capacity() > out.capacity() { out = buf; }
                        false
                    }
                    Reservation::Successor(frame) => {
                        pending = Some((immediate,frame));
                        false
                    }
                    Reservation::Direct => true,
                };
                std::thread::scope(|scope| {
                    let write = std::thread::Builder::new().spawn_scoped(scope, || {
                        sent = Some(send_frame(id,&pixels));
                    });
                    if write.is_err() { return; }
                    let entry = &m.pictures[next];
                    packet.resize(entry.size,0);
                    let spare = std::mem::replace(&mut out,Vec::new());
                    let decoded = read_at(file,entry.offset,&mut packet)
                        .and_then(|_| decode_frame(&mut decoder,&packet,spare,bytes));
                    if let Some(future) = decoded {
                        if direct {
                            pending = Some((next,future));
                        } else {
                            out = cache.keep(next,entry.pts,now,future);
                        }
                        next += 1;
                    } else {
                        // No speculative error changes the current reply.
                        // Reconstruct from a sync point on the next miss.
                        next = m.pictures.len();
                    }
                });
            }
        }
        if let Some(result) = sent { result?; } else { send_frame(id,&pixels)?; }
        let retired = cache.keep(target,now,now,pixels);
        if retired.capacity() > out.capacity() { out = retired; }
    }
}

pub fn open(mut file: File, probe: bool, pictures: bool, tracks: bool, selected: usize) -> Option<bool> {
    let length = file.seek(SeekFrom::End(0)).ok()? as usize;
    let mut header = [0u8; 12];
    read_at(&mut file, 0, &mut header)?;
    let mut movie = if &header[..4] == b"\x1a\x45\xdf\xa3" {
        let (movie, catalog) = mkv::parse(&mut file, length, selected, tracks)?;
        if tracks {
            validate(&movie, length)?;
            return Some(catalog.send());
        }
        movie
    } else if tracks || selected != 0 { return None; }
    else if &header[..4] == b"RIFF" && &header[8..] == b"AVI " {
        avi::parse(&mut file, length)?
    } else {
        isobmff::parse(&mut file, length)?
    };
    let frames = validate(&movie, length)?;
    if movie.codec >= 5 {
        let decoder = VideoDecoder::new(&movie)?;
        // Container tags only identify HEVC. The checked SPS determines
        // which frame layout both --probe/--video and --frames advertise.
        if let VideoDecoder::Hevc(d) = &decoder {
            if d.depth() == 10 { movie.codec = 7; }
        }
        if pictures { return serve(&mut file, &movie, decoder); }
    } else if pictures { return None; }
    let compressed = if movie.aac || movie.ac3 {
        let decoder = if movie.ac3 {
            Codec::Ac3(Box::new(ac3::Decoder::new(movie.rate, movie.channels)?))
        } else { Codec::Aac(Box::new(aac::Decoder::new(movie.rate, movie.channels)?)) };
        Some(Box::new(CompressedTrack { decoder, unit: if movie.ac3 { 1536 } else { 1024 },
            priming: movie.priming,
            audible: movie.audio_frames, position: 0, next: 0, buffer: Vec::new() }))
    } else { None };
    if !send(&movie, probe) { return None; }
    if probe { return Some(true); }
    let mut ends = Vec::new();
    let mut size = 0usize;
    for a in &movie.audio {
        size = size.checked_add(a.size)?;
        ends.push(size);
    }
    let format = audio::Format { width: 2, stride: movie.channels.max(1) * 2, float: false };
    let mut source = Sound { file, chunks: movie.audio, ends, format, index: 0, pos: 0, compressed,
        delay: movie.audio_delay, silence: movie.audio_delay,
        pcm_skip: if movie.aac || movie.ac3 { 0 } else { movie.priming } };
    if source.pcm_skip != 0 && !source.seek(0) { return None; }
    Some(wave::play_video(source, movie.rate, frames))
}
