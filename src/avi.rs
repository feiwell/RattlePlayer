// Single-RIFF AVI 1.0, indexed in presentation order. Media payloads stay on disk.
use std::fs::File;
use crate::video::{Chunk, Movie, Picture, read_at};

fn u16le(b: &[u8], at: usize) -> usize {
    u16::from_le_bytes([b[at], b[at + 1]]) as usize
}

fn u32le(b: &[u8], at: usize) -> usize {
    u32::from_le_bytes([b[at], b[at + 1], b[at + 2], b[at + 3]]) as usize
}

struct Item {
    id: [u8; 4],
    list: [u8; 4],
    data: usize,
    end: usize,
}

// Keep the parent's padded next offset distinct from the child's unpadded end.
fn next(file: &mut File, pos: &mut usize, end: usize, budget: &mut usize) -> Option<Item> {
    if *budget == 0 || *pos > end || end - *pos < 8 { return None; }
    *budget -= 1;
    let mut h = [0u8; 8];
    read_at(file, *pos, &mut h)?;
    let size = u32le(&h, 4);
    let mut data = *pos + 8;
    if size > end - data || size % 2 > end - data - size { return None; }
    let stop = data + size;
    *pos = stop + size % 2;
    let mut list = [0u8; 4];
    if &h[..4] == b"LIST" {
        if size < 4 { return None; }
        read_at(file, data, &mut list)?;
        data += 4;
    }
    Some(Item { id: [h[0], h[1], h[2], h[3]], list, data, end: stop })
}

struct Header {
    video: usize,
    audio: usize,
    step: usize,
    count: usize,
    image_bytes: usize,
}

fn stream(file: &mut File, list: &Item, id: usize, h: &mut Header, m: &mut Movie,
          budget: &mut usize) -> Option<()> {
    let mut s = [0u8; 56];
    let mut f = [0u8; 40];
    let mut have_header = false;
    let mut format_size = 0;
    let mut pos = list.data;
    while pos < list.end {
        let part = next(file, &mut pos, list.end, budget)?;
        let size = part.end - part.data;
        if &part.id[..] == b"strh" {
            if have_header || size < s.len() { return None; }
            read_at(file, part.data, &mut s)?;
            have_header = true;
        } else if &part.id[..] == b"strf" {
            if format_size != 0 || size < 16 { return None; }
            format_size = size;
            let n = size.min(f.len());
            read_at(file, part.data, &mut f[..n])?;
        }
    }
    let scale = u32le(&s, 20);
    let rate = u32le(&s, 24);
    if !have_header || format_size == 0 || scale == 0 || rate == 0 || u32le(&s, 28) != 0 {
        return None;
    }
    if &s[..4] == b"vids" {
        let height = u32le(&f, 8);
        let top_down = height >= 0x80000000;
        let rows = if top_down { 0xffffffff - height + 1 } else { height };
        if h.video != 2 || format_size < 40 || u32le(&f, 0) < 40 || u32le(&f, 0) > format_size
            || u32le(&f, 4) != m.width || rows != m.height || u16le(&f, 12) != 1
            || u16le(&f, 14) != 24 || u32le(&s, 32) != h.count {
            return None;
        }
        if &f[16..20] == b"MJPG" || &f[16..20] == b"mjpg" {
            m.codec = 1;
        } else if u32le(&f, 16) == 0 {
            m.codec = if top_down { 4 } else { 3 };
            h.image_bytes = ((m.width * 3 + 3) / 4) * 4 * rows;
        } else { return None; }
        h.video = id;
        h.step = scale;
        m.scale = rate;
        m.duration = h.count * scale;
    } else if &s[..4] == b"auds" {
        let channels = u16le(&f, 2);
        let hz = u32le(&f, 4);
        let stride = channels * 2;
        if h.audio != 2 || u16le(&f, 0) != 1 || (channels != 1 && channels != 2)
            || u16le(&f, 14) != 16 || hz == 0 || u16le(&f, 12) != stride
            || u32le(&f, 8) != hz * stride || rate != hz * scale
            || (u32le(&s, 44) != 0 && u32le(&s, 44) != stride) {
            return None;
        }
        h.audio = id;
        m.rate = hz;
        m.channels = channels;
    } else { return None; }
    Some(())
}

fn headers(file: &mut File, list: &Item, m: &mut Movie, budget: &mut usize) -> Option<Header> {
    // At most two streams; id 2 denotes an absent stream.
    let mut h = Header { video: 2, audio: 2, step: 0, count: 0, image_bytes: 0 };
    let mut pos = list.data;
    let mut streams = 0;
    let mut id = 0;
    while pos < list.end {
        let part = next(file, &mut pos, list.end, budget)?;
        if &part.id[..] == b"avih" {
            if streams != 0 || part.end - part.data < 56 { return None; }
            let mut a = [0u8; 56];
            read_at(file, part.data, &mut a)?;
            streams = u32le(&a, 24);
            h.count = u32le(&a, 16);
            m.width = u32le(&a, 32);
            m.height = u32le(&a, 36);
            // AVIF_MUSTUSEINDEX permits edits/reordering that a movi scan cannot honor.
            if u32le(&a, 12) & 0x20 != 0 || streams == 0 || streams > 2
                || h.count == 0 || h.count > 500000 || m.width == 0 || m.width > 4096
                || m.height == 0 || m.height > 2160 { return None; }
        } else if &part.list[..] == b"strl" {
            if id >= streams { return None; }
            stream(file, &part, id, &mut h, m, budget)?;
            id += 1;
        }
    }
    if h.video == 2 || id != streams { return None; }
    Some(h)
}

fn media(file: &mut File, list: &Item, h: &Header, m: &mut Movie, budget: &mut usize) -> Option<()> {
    let mut parents = [(0usize, 0usize); 8];
    let mut depth = 0;
    let mut pos = list.data;
    let mut end = list.end;
    loop {
        if pos == end {
            if depth == 0 { break; }
            depth -= 1;
            pos = parents[depth].0;
            end = parents[depth].1;
            continue;
        }
        let part = next(file, &mut pos, end, budget)?;
        if &part.list[..] == b"rec " {
            if depth == parents.len() { return None; }
            parents[depth] = (pos, end);
            depth += 1;
            pos = part.data;
            end = part.end;
            continue;
        }
        if part.id[0] != b'0' || (part.id[1] != b'0' && part.id[1] != b'1') { continue; }
        let id = (part.id[1] - b'0') as usize;
        let size = part.end - part.data;
        if &part.id[2..] == b"dc" || &part.id[2..] == b"db" {
            if id != h.video || size == 0 || size > 32 * 1024 * 1024 || m.pictures.len() >= h.count
                || (h.image_bytes != 0 && size != h.image_bytes) { return None; }
            let pts = m.pictures.len() * h.step;
            m.pictures.push(Picture { pts, offset: part.data, size });
        } else if &part.id[2..] == b"wb" {
            if id != h.audio || size % (2 * m.channels) != 0 || m.audio.len() >= 500000 { return None; }
            if size != 0 { m.audio.push(Chunk { offset: part.data, size }); }
        }
    }
    if m.pictures.len() != h.count || (m.channels != 0 && m.audio.is_empty()) { return None; }
    Some(())
}

pub fn parse(file: &mut File, length: usize) -> Option<Movie> {
    if length < 12 { return None; }
    let mut riff = [0u8; 12];
    read_at(file, 0, &mut riff)?;
    if &riff[..4] != b"RIFF" || &riff[8..] != b"AVI " || u32le(&riff, 4) != length - 8 {
        return None;
    }
    let mut movie = Movie::empty();
    let mut header = None;
    let mut pos = 12;
    let mut budget = 2000000;
    while pos < length {
        let part = next(file, &mut pos, length, &mut budget)?;
        if &part.list[..] == b"hdrl" {
            if header.is_some() { return None; }
            header = Some(headers(file, &part, &mut movie, &mut budget)?);
        } else if &part.list[..] == b"movi" {
            if !movie.pictures.is_empty() { return None; }
            media(file, &part, header.as_ref()?, &mut movie, &mut budget)?;
        }
    }
    if movie.pictures.is_empty() { return None; }
    Some(movie)
}
