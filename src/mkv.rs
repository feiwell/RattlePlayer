// Local Matroska (RFC 9559). Index block ranges, not media payloads. A single
// segment and a single continuous audio clock feed the existing Movie protocol.
use std::fs::File;
use crate::ebml::{Block, Element, Reader};
use crate::video::{Chunk, Movie, Picture};
use crate::{audio, isobmff, wave};

const US: usize = 1_000_000;
const MAX_US: usize = 1_000_000 * US;
const LIMIT: usize = 500000;

fn header(r: &mut Reader<'_>, e: &Element) -> Option<()> {
    if e.id != 0x1a45dfa3 || e.end-e.start > 4096 { return None; }
    let mut pos = e.start;
    let mut matroska = false;
    while pos < e.end {
        let field = r.next(&mut pos, e.end)?;
        match field.id {
            0x4282 => {
                if matroska || r.bytes(&field, 8)?.as_slice() != b"matroska" { return None; }
                matroska = true;
            }
            0x42f7 => if r.uint(&field)? != 1 { return None; },
            0x42f2 => if r.uint(&field)? != 4 { return None; },
            0x42f3 => if r.uint(&field)? != 8 { return None; },
            0x4285 => if r.uint(&field)? > 4 { return None; },
            _ => (),
        }
    }
    if matroska { Some(()) } else { None }
}

// Keep the Matroska clock in nanoseconds per tick, and round each absolute
// timestamp once to microseconds. Never accumulate rounded packet durations.
fn micros(ticks: usize, scale: usize) -> Option<usize> {
    let ns = ticks.checked_mul(scale)?;
    if ns > MAX_US*1000 { return None; }
    Some((ns+500)/1000)
}

fn info(r: &mut Reader<'_>, e: &Element) -> Option<(usize,usize)> {
    let mut pos = e.start;
    let mut scale = None;
    let mut duration = None;
    while pos < e.end {
        let f = r.next(&mut pos, e.end)?;
        if f.id == 0x2ad7b1 {
            if scale.is_some() { return None; }
            scale = Some(r.uint(&f)?);
        } else if f.id == 0x4489 {
            if duration.is_some() { return None; }
            duration = Some(r.float(&f)?);
        }
    }
    let scale = scale.unwrap_or(1_000_000);
    if scale == 0 || scale > 1_000_000_000 { return None; }
    let us = duration.unwrap_or(0.0) * scale as f64 / 1000.0;
    if us > MAX_US as f64 { return None; }
    Some((scale, (us+0.5) as usize))
}

struct Tracks {
    video: usize,
    sound: usize,
    has_audio: bool,
    ids: Vec<usize>,
    entries: Vec<Entry>,
    default_ns: usize,
    codec_delay_ns: usize,
    lacing: bool,
}

// TrackNumber is the identifier in a Block, not TrackUID or a list index.
struct Entry {
    number: usize,
    codec: usize, // 1 PCM, 2 AAC, 3 AC-3, 4 UTF8, 5 ASS
    default: bool,
    rate: usize,
    channels: usize,
    language: Vec<u8>,
    name: Vec<u8>,
    delay: usize,
    lacing: bool,
}

struct Caption {
    number: usize,
    start: usize,
    end: usize,
    offset: usize,
    size: usize,
}

pub struct Catalog {
    tracks: Tracks,
    captions: Vec<Caption>,
    origin: usize,
}

fn emit32(n: usize) -> bool { wave::emit(&(n as u32).to_le_bytes()) }

impl Catalog {
    // Only expose bounded ranges. Text is loaded lazily for the selected
    // language, and does not ride the picture or PCM pipe.
    pub fn send(&self) -> bool {
        let t = &self.tracks;
        if !wave::emit(b"RPT1") || !emit32(t.sound) || !emit32(t.entries.len())
            || !emit32(self.captions.len()) { return false; }
        for e in &t.entries {
            for field in [e.number, e.codec, e.default as usize, e.rate, e.channels,
                          e.language.len(), e.name.len()] {
                if !emit32(field) { return false; }
            }
            if !wave::emit(&e.language) || !wave::emit(&e.name) { return false; }
        }
        let mut batch = Vec::with_capacity(32768);
        for c in &self.captions {
            batch.extend_from_slice(&(c.number as u32).to_le_bytes());
            for field in [c.start.saturating_sub(self.origin), c.end-self.origin, c.offset] {
                batch.extend_from_slice(&(field as u64).to_le_bytes());
            }
            batch.extend_from_slice(&(c.size as u32).to_le_bytes());
            if batch.len() == 32768 {
                if !wave::emit(&batch) { return false; }
                batch.clear();
            }
        }
        wave::emit(&batch)
    }
}

// RFC 9559 §5.1.4.1.28.16–27. Only inspect direct children of Video/Colour.
// Leave unrelated fields (including mastering metadata) in their own ranges.
fn colour(r: &mut Reader<'_>, e: &Element) -> Option<crate::video_color::Fields> {
    let mut state = ([None; 4], [false; 4]);
    let mut pos = e.start;
    while pos < e.end {
        let f = r.next(&mut pos, e.end)?;
        if let Some(slot) = color_rules::matroska_slot(f.id) {
            let raw = if f.start == f.end { None } else { Some(r.uint(&f)?) };
            state = color_rules::matroska_add(state, slot, raw)?;
        }
    }
    Some(state.0)
}

fn video_format(r: &mut Reader<'_>, e: &Element, m: &mut Movie) -> Option<()> {
    let mut pos = e.start;
    let mut seen_colour = false;
    let mut geometry = [None; 7];
    while pos < e.end {
        let f = r.next(&mut pos, e.end)?;
        match f.id {
            0xb0 => {
                if m.width != 0 { return None; }
                m.width = r.uint(&f)?;
                if m.width == 0 || m.width > 4096 { return None; }
            }
            0xba => {
                if m.height != 0 { return None; }
                m.height = r.uint(&f)?;
                if m.height == 0 || m.height > 2160 { return None; }
            }
            0x9a => if r.uint(&f)? == 1 { return None; }, // interlaced
            0x53b8 => if r.uint(&f)? != 0 { return None; }, // stereo
            0x55b0 => {
                if seen_colour { return None; }
                m.color = colour(r, &f)?;
                seen_colour = true;
            }
            _ => if let Some(slot) = mkv_geometry::slot(f.id) {
                let raw = if f.start == f.end { None } else { Some(r.uint(&f)?) };
                geometry = mkv_geometry::add(geometry, slot, raw)?;
            },
        }
    }
    // EBML imposes no field order. Resolve only once both source dimensions
    // are known, preserving the original plane layout for the decoder.
    let (crop, display) = mkv_geometry::resolve(m.width, m.height, geometry)?;
    m.crop = crop;
    m.display = display;
    Some(())
}

fn audio_format(r: &mut Reader<'_>, e: &Element, codec: usize) -> Option<(usize,usize)> {
    let mut pos = e.start;
    let mut rate = None;
    let mut output = None;
    let mut channels = None;
    let mut depth = None;
    while pos < e.end {
        let f = r.next(&mut pos, e.end)?;
        match f.id {
            0xb5 => { if rate.is_some() { return None; } rate = Some(r.float(&f)?); }
            0x78b5 => { if output.is_some() { return None; } output = Some(r.float(&f)?); }
            0x9f => { if channels.is_some() { return None; } channels = Some(r.uint(&f)?); }
            0x6264 => { if depth.is_some() { return None; } depth = Some(r.uint(&f)?); }
            _ => (),
        }
    }
    let hz = rate.unwrap_or(8000.0);
    if hz > 96000.0 || output.unwrap_or(hz) != hz || (codec == 1 && depth != Some(16)) { return None; }
    let rate = hz as usize;
    let channels = channels.unwrap_or(1);
    if rate as f64 != hz || !audio::supported_rate(rate) || channels == 0 { return None; }
    if codec == 3 {
        if channels > 6 || (rate != 48000 && rate != 44100 && rate != 32000) { return None; }
    } else if channels > 2 { return None; }
    Some((rate, channels))
}

fn track(r: &mut Reader<'_>, e: &Element, t: &mut Tracks, m: &mut Movie) -> Option<()> {
    let mut pos = e.start;
    let mut num = None;
    let mut kind = None;
    let mut codec = None;
    let mut private = None;
    let mut format = None;
    let mut default_ns = None;
    let mut codec_delay = None;
    let mut lacing = true;
    let mut language = Vec::new();
    let mut ietf = Vec::new();
    let mut name = Vec::new();
    let mut default = true;
    let mut enabled = true;
    while pos < e.end {
        let f = r.next(&mut pos, e.end)?;
        match f.id {
            0xd7 => { if num.is_some() { return None; } num = Some(r.uint(&f)?); }
            0x83 => { if kind.is_some() { return None; } kind = Some(r.uint(&f)?); }
            0x86 => { if codec.is_some() { return None; } codec = Some(r.bytes(&f, 128)?); }
            0x22b59c => language = r.bytes(&f, 64)?,
            0x22b59d => ietf = r.bytes(&f, 64)?,
            0x536e => name = r.bytes(&f, 512)?,
            0x88 => default = r.uint(&f)? != 0,
            0xb9 => enabled = r.uint(&f)? != 0,
            0x63a2 => { if private.is_some() { return None; } private = Some(f); }
            0xe0 | 0xe1 => { if format.is_some() { return None; } format = Some(f); }
            0x23e383 => {
                if default_ns.is_some() { return None; }
                let ns = r.uint(&f)?;
                if ns == 0 || ns > MAX_US*1000 { return None; }
                default_ns = Some(ns);
            }
            0x9c => lacing = r.uint(&f)? != 0,
            0x23314f => if r.float(&f)? != 1.0 { return None; },
            0x537f => if r.uint(&f)? != 0 { return None; },
            0x56aa => {
                if codec_delay.is_some() { return None; }
                codec_delay = Some(r.uint(&f)?);
            }
            0x6d80 => return None, // ContentEncodings change the block bytes.
            _ => (),
        }
    }
    let id = num?;
    let codec = codec?;
    let delay = codec_delay.unwrap_or(0);
    if delay > 1_000_000_000 || (delay != 0 && kind != Some(2)) { return None; }
    if id == 0 || id > 0xffffffff || t.ids.len() >= 65 || t.ids.contains(&id) { return None; }
    t.ids.push(id);
    if !ietf.is_empty() { language = ietf; }
    if !enabled { return Some(()); }
    match kind? {
        1 => {
            let v = format?;
            if t.video != 0 || v.id != 0xe0 { return None; }
            m.codec = if codec.as_slice() == b"V_MPEG4/ISO/AVC" { 5 }
                else if codec.as_slice() == b"V_MPEGH/ISO/HEVC" { 6 } else { return None; };
            video_format(r, &v, m)?;
            m.config = r.bytes(&private?, 65536)?;
            t.video = id;
            t.default_ns = default_ns.unwrap_or(0);
        }
        2 => {
            let a = format?;
            if a.id != 0xe1 { return None; }
            let kind = if codec.as_slice() == b"A_AAC" || codec.as_slice() == b"A_AAC/MPEG4/LC" { 2 }
                else if codec.as_slice() == b"A_PCM/INT/LIT" { 1 }
                else if codec.as_slice() == b"A_AC3" { 3 } else { 0 };
            t.has_audio = true;
            if kind == 0 { return Some(()); }
            let (rate, channels) = audio_format(r, &a, kind)?;
            if kind == 2 {
                let asc = r.bytes(&private?, 64)?;
                if isobmff::asc_channels(&asc, rate)? != channels { return None; }
            } else if kind == 1 && delay != 0 { return None; }
            t.entries.push(Entry { number: id, codec: kind, default, rate, channels, language, name, delay, lacing });
        }
        17 => {
            let kind = if codec.as_slice() == b"S_TEXT/UTF8" { 4 }
                else if codec.as_slice() == b"S_TEXT/ASS" { 5 } else { return Some(()); };
            t.entries.push(Entry { number: id, codec: kind, default, rate: 0, channels: 0,
                                   language, name, delay, lacing });
        }
        _ => return None,
    }
    Some(())
}

fn tracks(r: &mut Reader<'_>, e: &Element, m: &mut Movie, requested: usize) -> Option<Tracks> {
    let mut t = Tracks { video: 0, sound: 0, default_ns: 0, codec_delay_ns: 0, has_audio: false,
                         lacing: true, ids: Vec::new(), entries: Vec::new() };
    let mut pos = e.start;
    while pos < e.end {
        let f = r.next(&mut pos, e.end)?;
        if f.id == 0xae { track(r, &f, &mut t, m)?; }
    }
    if t.video == 0 { return None; }
    for a in &t.entries {
        if a.codec > 3 || (requested != 0 && a.number != requested) { continue; }
        if t.sound != 0 && !a.default { continue; }
        t.sound = a.number;
        t.codec_delay_ns = a.delay;
        t.lacing = a.lacing;
        m.rate = a.rate;
        m.channels = a.channels;
        m.aac = a.codec == 2;
        m.ac3 = a.codec == 3;
        if a.default || requested != 0 { break; }
    }
    if t.sound == 0 && (t.has_audio || requested != 0) { return None; }
    Some(t)
}

struct Timeline {
    ns: usize,
    audio_start: Option<usize>,
    audio_frames: usize,
    last: usize,
    last_duration: usize,
    collect: bool,
    captions: Vec<Caption>,
}

impl Timeline {
    fn append(&mut self, m: &mut Movie, t: &Tracks, base: usize, b: Block,
              key: bool, duration: usize) -> Option<()> {
        if b.track != t.video && b.track != t.sound {
            if !t.ids.contains(&b.track) { return None; }
            if self.collect && duration > 0 && b.frames.len() == 1 && b.flags & 14 == 0 {
                for e in &t.entries {
                    if e.number != b.track || e.codec < 4 { continue; }
                    let (offset, size) = b.frames[0];
                    if size > 65536 || self.captions.len() >= 100000 { return None; }
                    let ticks = if b.time < 0 { base.checked_sub((-b.time) as usize)? }
                                else { base.checked_add(b.time as usize)? };
                    let start = micros(ticks, self.ns)?;
                    let end = micros(ticks.checked_add(duration)?, self.ns)?;
                    if start < end { self.captions.push(Caption { number: e.number, start, end, offset, size }); }
                    break;
                }
            }
            return Some(());
        }
        if b.flags & 8 != 0 || b.frames.is_empty() { return None; }
        let ticks = if b.time < 0 { base.checked_sub((-b.time) as usize)? }
                    else { base.checked_add(b.time as usize)? };
        let pts = micros(ticks, self.ns)?;
        if b.track == t.video {
            if b.flags & 6 != 0 || b.frames.len() != 1 || m.pictures.len() >= LIMIT { return None; }
            let (offset, size) = b.frames[0];
            if size == 0 || size > 32*1024*1024 { return None; }
            // A later HEVC leading picture can have an earlier display time.
            // Keep this index in Block order; finish() sorts only m.order.
            if key { m.sync.push(m.pictures.len()); }
            if m.pictures.is_empty() || pts > self.last {
                self.last = pts;
                self.last_duration = micros(duration, self.ns)?;
            }
            m.pictures.push(Picture { pts, offset, size });
        } else if b.track == t.sound && t.sound != 0 {
            if !t.lacing && b.flags & 6 != 0 { return None; }
            // Compare with cumulative samples rather than each rounded interval.
            // One tick accounts for the two independently rounded block times.
            if let Some(start) = self.audio_start {
                let expected = start + (self.audio_frames*US + m.rate/2)/m.rate;
                if pts < start || pts.max(expected)-pts.min(expected) > (self.ns+999)/1000+1 { return None; }
            } else { self.audio_start = Some(pts); }
            for &(offset, size) in &b.frames {
                if m.audio.len() >= LIMIT || size == 0 || size > 32*1024*1024 { return None; }
                let count = if m.aac {
                    if size > 8192 { return None; }
                    1024
                } else if m.ac3 {
                    if size < 128 || size > 3840 || size%2 != 0 { return None; }
                    1536
                } else {
                    let stride = 2*m.channels;
                    if size%stride != 0 { return None; }
                    size/stride
                };
                self.audio_frames += count;
                if self.audio_frames > 0xffffffff { return None; }
                m.audio.push(Chunk { offset, size });
            }
        } else { return None; }
        Some(())
    }

    fn cluster(&mut self, r: &mut Reader<'_>, e: &Element, t: &Tracks, m: &mut Movie) -> Option<()> {
        let mut pos = e.start;
        let mut base = None;
        while pos < e.end {
            let f = r.next(&mut pos, e.end)?;
            match f.id {
                0xe7 => {
                    if base.is_some() { return None; }
                    base = Some(r.uint(&f)?);
                }
                0xa3 => {
                    let b = r.block(&f)?;
                    let key = b.flags & 128 != 0;
                    self.append(m, t, base?, b, key, 0)?;
                }
                0xa0 => {
                    let mut sub = f.start;
                    let mut key = true;
                    let mut duration = None;
                    let mut block = None;
                    while sub < f.end {
                        let item = r.next(&mut sub, f.end)?;
                        match item.id {
                            0xa1 => { if block.is_some() { return None; } block = Some(r.block(&item)?); }
                            0xfb => { r.uint(&item)?; key = false; }
                            0x9b => {
                                if duration.is_some() { return None; }
                                duration = Some(r.uint(&item)?);
                            }
                            0xa4 | 0x75a2 | 0x75a1 => return None, // codec change, discard padding, additions
                            _ => (),
                        }
                    }
                    self.append(m, t, base?, block?, key, duration.unwrap_or(0))?;
                }
                0xaf | 0xa1 => return None,
                _ => (),
            }
        }
        base?;
        Some(())
    }

    fn finish(&self, m: &mut Movie, t: &Tracks, duration: usize) -> Option<()> {
        if m.pictures.is_empty() || m.sync.first() != Some(&0) { return None; }
        let origin = m.pictures[0].pts;
        let mut reordered = false;
        let mut prev = 0;
        for p in &mut m.pictures {
            p.pts = p.pts.checked_sub(origin)?;
            if p.pts < prev { reordered = true; }
            prev = p.pts;
        }
        if reordered { isobmff::display_order(m)?; }
        m.scale = US;
        let last = self.last-origin;
        let step = (t.default_ns+500)/1000;
        let tick = (self.ns+999)/1000;
        let mut nominal = 0;
        // Millisecond timestamps may hide a fractional frame period. Use
        // the unrounded period only if every presentation timestamp agrees.
        if step > 0 && t.default_ns <= MAX_US*1000/m.pictures.len() {
            nominal = (t.default_ns*m.pictures.len()+500)/1000;
            for i in 0..m.pictures.len() {
                let j = if reordered { m.order[i] } else { i };
                let actual = m.pictures[j].pts;
                let expected = (t.default_ns*i+500)/1000;
                if actual.max(expected)-actual.min(expected) > tick {
                    nominal = 0;
                    break;
                }
            }
        }
        // Segment duration may include an audio tail. Prefer an explicit
        // video BlockDuration, then a plausible segment end, then DefaultDuration.
        m.duration = if self.last_duration != 0 { last+self.last_duration }
            else if duration > self.last && (step == 0 || duration-self.last <= step+tick) { duration-origin }
            else if nominal > last { nominal }
            else if step != 0 { last+step }
            else if m.pictures.len() > 1 {
                let i = m.pictures.len()-2;
                let penultimate = if reordered { m.order[i] } else { i };
                last + (last-m.pictures[penultimate].pts)
            } else { return None; };
        if t.sound != 0 {
            // A packet's presentation time is its block time minus CodecDelay.
            // Compare in ns before rounding to avoid subtracting below zero.
            let start = self.audio_start?*1000;
            let zero = origin*1000 + t.codec_delay_ns;
            let gap = start.max(zero)-start.min(zero);
            let samples = (gap/1_000_000_000)*m.rate
                + (gap%1_000_000_000*m.rate+500_000_000)/1_000_000_000;
            if start > zero {
                m.audio_delay = samples;
            } else {
                m.priming = samples;
                // A whole AAC priming unit at 48 kHz is 21.333 ms. Matroska
                // commonly rounds that lead to 21 ms, not exactly 1024 samples.
                let nearest = (samples+512)/1024*1024;
                if m.aac && t.codec_delay_ns == 0 && nearest != 0 && self.ns <= 1_000_000
                    && nearest.max(samples)-nearest.min(samples) <= (self.ns*m.rate+999_999_999)/1_000_000_000 {
                    m.priming = nearest;
                }
            }
            if m.priming >= self.audio_frames { return None; }
            m.audio_frames = self.audio_frames - m.priming;
        }
        Some(())
    }
}

pub fn parse(file: &mut File, length: usize, requested: usize, collect: bool) -> Option<(Movie,Catalog)> {
    let mut r = Reader::new(file, length);
    let mut pos = 0;
    let root = r.next(&mut pos, length)?;
    header(&mut r, &root)?;
    let segment = r.segment(&mut pos)?;
    if segment.id != 0x18538067 || pos != length { return None; }
    let mut movie = Movie::empty();
    let mut clock = None;
    let mut streams = None;
    let mut clusters = Vec::new();
    pos = segment.start;
    while pos < segment.end {
        let e = r.next(&mut pos, segment.end)?;
        match e.id {
            0x1549a966 => { if clock.is_some() { return None; } clock = Some(info(&mut r, &e)?); }
            0x1654ae6b => { if streams.is_some() { return None; } streams = Some(tracks(&mut r, &e, &mut movie, requested)?); }
            0x1f43b675 => {
                if clusters.len() >= LIMIT { return None; }
                clusters.push(e);
            }
            0x18538067 | 0x1a45dfa3 => return None,
            _ => (), // SeekHead/Cues, tags and attachments aren't needed for local indexing.
        }
    }
    let (ns, duration) = clock?;
    let tracks = streams?;
    let mut timeline = Timeline { ns, audio_start: None, audio_frames: 0, last: 0, last_duration: 0,
                                  collect, captions: Vec::new() };
    for cluster in &clusters { timeline.cluster(&mut r, cluster, &tracks, &mut movie)?; }
    let origin = movie.pictures.first()?.pts;
    timeline.finish(&mut movie, &tracks, duration)?;
    let mut captions = Vec::new();
    for c in timeline.captions {
        if c.end > origin && c.start < origin+movie.duration { captions.push(c); }
    }
    Some((movie, Catalog { tracks, captions, origin }))
}
