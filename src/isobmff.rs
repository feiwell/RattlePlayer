// Non-fragmented QuickTime / ISO BMFF. Index the compressed samples without
// reading mdat. AVC/HEVC offsets and sync samples stay in decoding order.
use crate::video::{read_at, Chunk, Movie, Picture};
use std::fs::File;

const MAX_MOOV: usize = 64 * 1024 * 1024;

fn short(b: &[u8], i: usize) -> usize {
    u16::from_be_bytes([b[i], b[i+1]]) as usize
}

fn word(b: &[u8], i: usize) -> usize {
    u32::from_be_bytes([b[i], b[i+1], b[i+2], b[i+3]]) as usize
}

fn wide(b: &[u8], i: usize) -> usize {
    (word(b, i) << 32) | word(b, i+4)
}

// A missing optional child is an empty slice. A duplicate, empty or malformed
// requested child fails the parse; unknown sibling payloads are skipped.
fn child<'a>(parent: &'a [u8], name: &[u8]) -> Option<&'a [u8]> {
    let mut found = &parent[..0];
    let mut pos = 0;
    let mut boxes = 0;
    while pos < parent.len() {
        if boxes >= 4096 { return None; }
        boxes += 1;
        let (h, n) = mp4_box::extent(&parent[pos..], parent.len()-pos)?;
        if &parent[pos+4..pos+8] == name {
            if n == h || !found.is_empty() { return None; }
            found = &parent[pos+h..pos+n];
        }
        pos += n;
    }
    Some(found)
}

// Optional VisualSampleEntry metadata. ICC profiles and unknown colour types
// can coexist with numeric colour information. A single pasp describes the
// display ratio independently of the number of decoded samples.
fn video_metadata(extensions: &[u8], movie: &mut Movie) -> Option<()> {
    let mut pos = 0;
    let mut boxes = 0;
    while pos < extensions.len() {
        if boxes >= 4096 { return None; }
        boxes += 1;
        let (h, n) = mp4_box::extent(&extensions[pos..], extensions.len()-pos)?;
        let tag = &extensions[pos+4..pos+8];
        let data = &extensions[pos+h..pos+n];
        pos += n;
        if tag == b"pasp" {
            if movie.display.is_some() { return None; }
            movie.display = Some(mp4_box::pasp(data, movie.width, movie.height)?);
        } else if tag == b"colr" {
            let fields = mp4_colr::parse(data)?;
            if fields[1].is_none() { continue; } // ICC or unknown type
            if movie.color[1].is_some() { return None; }
            movie.color = fields;
        }
    }
    Some(())
}

fn clock(header: &[u8]) -> Option<(usize, usize)> {
    if header.len() < 20 { return None; }
    let (scale, duration) = if header[0] == 0 {
        (word(header, 12), word(header, 16))
    } else if header[0] == 1 && header.len() >= 32 {
        (word(header, 20), wide(header, 24))
    } else { return None; };
    if scale == 0 { return None; }
    Some((scale, duration))
}

// One unit-rate edit. AAC priming consumes samples. In contrast, a video edit
// starting at the first composition time cancels the muxer's timestamp bias
// without shortening the video. More general trimming needs a separate index.
fn edit(track: &[u8], movie_scale: usize, scale: usize, duration: usize, aac: bool, origin: i64)
        -> Option<(usize, usize)> {
    let edits = child(track, b"edts")?;
    if edits.is_empty() { return Some((0, duration)); }
    let list = child(edits, b"elst")?;
    if list.len() < 8 || word(list, 4) != 1 || movie_scale == 0 { return None; }
    let (span, start) = if word(list, 0) == 0 && list.len() == 20 {
        if word(list, 16) != 65536 { return None; }
        (word(list, 8), word(list, 12))
    } else if word(list, 0) == 0x01000000 && list.len() == 28 {
        if word(list, 24) != 65536 { return None; }
        (wide(list, 8), wide(list, 16))
    } else { return None; };
    if span == 0 { return None; }
    if aac {
        if start >= duration { return None; }
    } else if origin < 0 || start != origin as usize || (list[0] == 0 && start >= 0x80000000) {
        return None;
    }
    let remaining = if aac { duration - start } else { duration };
    let ticks = remaining.checked_mul(movie_scale)?;
    if span > (ticks-1) / scale + 1 { return None; }
    // Preserve exact mdhd duration if elst represents it within one tick.
    if span >= ticks / scale { return Some((start, remaining)); }
    if !aac { return None; }
    let playable = span.checked_mul(scale)?.checked_add(movie_scale/2)? / movie_scale;
    if playable == 0 || playable > remaining { return None; }
    Some((start, playable))
}

// MPEG-4 descriptors use 1..4 length bytes; writers may pad to four bytes.
fn descriptor(data: &[u8], tag: u8) -> Option<&[u8]> {
    if data.len() < 2 || data[0] != tag { return None; }
    let mut length = 0usize;
    for i in 1..5 {
        if i >= data.len() { return None; }
        let b = data[i];
        length = (length << 7) | (b & 127) as usize;
        if b & 128 == 0 {
            let start = i+1;
            if length > data.len()-start { return None; }
            return Some(&data[start..start+length]);
        }
    }
    None
}

fn decoder_config(extensions: &[u8]) -> Option<&[u8]> {
    let esds = child(extensions, b"esds")?;
    if esds.len() < 4 || word(esds, 0) != 0 { return None; }
    let es = descriptor(&esds[4..], 3)?;
    // ES_ID, flags and priority. No dependencies, URLs or external clocks.
    if es.len() < 3 || es[2] & 0xe0 != 0 { return None; }
    let config = descriptor(&es[3..], 4)?;
    if config.len() < 13 { return None; }
    Some(config)
}

fn aac_description(extensions: &[u8], scale: usize) -> Option<usize> {
    let config = decoder_config(extensions)?;
    if config[0] != 0x40 || config[1] != 0x15 { return None; }
    let asc = descriptor(&config[13..], 5)?;
    asc_channels(asc, scale)
}

// Matroska A_AAC carries the same AudioSpecificConfig in CodecPrivate.
pub fn asc_channels(asc: &[u8], scale: usize) -> Option<usize> {
    if asc.len() < 2 { return None; }
    let flags = short(asc, 0);
    // MPEG-4 AAC LC, indexed frequency, mono/stereo, 1024 samples per AU,
    // no core coder dependency or GA extensions. Never treat HE-AAC as LC.
    let freq = (flags >> 7) & 15;
    let channels = (flags >> 3) & 15;
    let rates = [96000usize, 88200, 0, 48000, 44100, 32000, 24000, 22050,
                 16000, 12000, 11025, 8000, 0, 0, 0, 0];
    if flags >> 11 != 2 || flags & 7 != 0 || (channels != 1 && channels != 2)
        || rates[freq] != scale { return None; }
    // FFmpeg commonly emits syncExtensionType 0x2b7, AOT 5, sbrPresentFlag=0.
    if asc.len() != 2 && &asc[2..] != b"\x56\xe5\x00" { return None; }
    Some(channels)
}

fn description(stsd: &[u8], video: bool, scale: usize, movie: &mut Movie) -> Option<()> {
    if stsd.len() < 16 || word(stsd, 0) != 0 || word(stsd, 4) != 1 { return None; }
    let (h, n) = mp4_box::extent(&stsd[8..], stsd.len()-8)?;
    if n != stsd.len()-8 { return None; }
    let codec = &stsd[12..16];
    let entry = &stsd[8+h..];
    if entry.len() < 28 || short(entry, 6) != 1 { return None; }
    if video {
        if entry.len() < 78 || movie.codec != 0 { return None; }
        movie.codec = if codec == b"jpeg" || codec == b"mjpa" { 1 }
                      else if codec == b"png " { 2 }
                      else if codec == b"avc1" || codec == b"hvc1" || codec == b"hev1" {
                          let hevc = codec != b"avc1";
                          let config = child(&entry[78..], if hevc { b"hvcC" } else { b"avcC" })?;
                          if config.len() < 7 || config.len() > 65536 || config[0] != 1 { return None; }
                          movie.config = config.to_vec();
                          if hevc { 6 } else { 5 }
                      }
                      else if codec == b"mp4v" {
                          let config = decoder_config(&entry[78..])?;
                          if config[0] != 0x6c || config[1] != 0x11 { return None; }
                          1
                      } else { return None; };
        movie.width = short(entry, 24);
        movie.height = short(entry, 26);
        if movie.width == 0 || movie.width > 4096 || movie.height == 0 || movie.height > 2160 {
            return None;
        }
        if movie.codec >= 5 { video_metadata(&entry[78..], movie)?; }
    } else {
        let version = short(entry, 8);
        if movie.channels != 0 || short(entry, 18) != 16 || version > 1
            || (version == 1 && entry.len() < 44) { return None; }
        movie.channels = short(entry, 16);
        movie.rate = scale;
        let rate = short(entry, 24);
        if movie.channels == 0 || movie.channels > 2 || short(entry, 26) != 0 { return None; }
        // A 16.16 sample entry cannot represent 88.2/96 kHz. FFmpeg puts
        // half the true AAC rate there; require ASC and mdhd to agree exactly.
        if rate != scale && !(scale > 65535 && (rate == 0 || (codec == b"mp4a" && rate*2 == scale))) {
            return None;
        }
        if codec == b"mp4a" && version == 0 {
            // AudioSampleEntry frequently signals 2 even for a mono ASC.
            movie.channels = aac_description(&entry[28..], scale)?;
            movie.aac = true;
        } else if codec != b"sowt" { return None; }
    }
    Some(())
}

// stts is run-length encoded. PCM runs stay compact even for long tracks.
fn timeline(stts: &[u8], video: bool, samples: usize, movie: &mut Movie) -> Option<usize> {
    let runs = mp4_box::table(stts, 8)?;
    let mut count = 0;
    let mut pts = 0usize;
    for i in 0..runs {
        let n = word(stts, 8 + i*8);
        let step = word(stts, 12 + i*8);
        if n == 0 || n > samples-count || step == 0 { return None; }
        if video {
            for _ in 0..n {
                movie.pictures.push(Picture { pts, offset: 0, size: 0 });
                pts += step;
            }
        } else if movie.aac {
            // stts may shorten the last access unit for encoder end padding.
            if step > 1024 || (step != 1024 && (n != 1 || count+n != samples)) { return None; }
            pts += n*step;
        } else {
            if step != 1 { return None; }
            pts += n;
        }
        count += n;
    }
    if count != samples { return None; }
    Some(pts)
}

// Sort only the permutation, never the samples used by stsc or the decoder.
// Bottom-up merges keep both stack depth and work bounded for arbitrary CTTS.
pub fn display_order(movie: &mut Movie) -> Option<()> {
    let count = movie.pictures.len();
    let mut tmp = Vec::new();
    tmp.resize(count, 0usize);
    for i in 0..count { movie.order.push(i); }
    let mut width = 1;
    while width < count {
        let mut base = 0;
        while base < count {
            let mid = (base + width).min(count);
            let end = (mid + width).min(count);
            let mut left = base;
            let mut right = mid;
            for out in base..end {
                if right == end || (left < mid && movie.pictures[movie.order[left]].pts
                                              < movie.pictures[movie.order[right]].pts) {
                    tmp[out] = movie.order[left];
                    left += 1;
                } else {
                    tmp[out] = movie.order[right];
                    right += 1;
                }
            }
            base = end;
        }
        movie.order[..].copy_from_slice(&tmp);
        width *= 2;
    }
    for i in 1..count {
        if movie.pictures[movie.order[i-1]].pts >= movie.pictures[movie.order[i]].pts {
            return None;
        }
    }
    Some(())
}

fn composition(ctts: &[u8], duration: usize, movie: &mut Movie) -> Option<i64> {
    if ctts.len() < 8 || (word(ctts, 0) != 0 && word(ctts, 0) != 0x01000000) { return None; }
    let runs = word(ctts, 4);
    if runs == 0 || runs > movie.pictures.len() || ctts.len()-8 != runs*8 { return None; }
    let mut origin = 0i64;
    let mut row = 0;
    let mut reordered = false;
    for i in 0..runs {
        let count = word(ctts, 8+8*i);
        if count == 0 || count > movie.pictures.len() - row { return None; }
        let raw = word(ctts, 12+8*i) as i64;
        let offset = if ctts[0] == 1 && raw >= 0x80000000 { raw - 0x100000000 } else { raw };
        if i == 0 { origin = offset; }
        for j in row..row+count {
            // At most 500000 unsigned 32-bit STTS deltas fit in i64.
            let pts = movie.pictures[j].pts as i64 + offset - origin;
            if pts < 0 || pts as usize >= duration { return None; }
            if j > 0 && pts as usize <= movie.pictures[j-1].pts { reordered = true; }
            movie.pictures[j].pts = pts as usize;
        }
        row += count;
    }
    if row != movie.pictures.len() { return None; }
    if reordered { display_order(movie)?; }
    Some(origin)
}

fn sync_samples(stbl: &[u8], samples: usize, movie: &mut Movie) -> Option<()> {
    // An HEVC CRA may precede pictures whose PTS is earlier than its own.
    // stss numbers index the compressed packets, never the display permutation.
    let sync = child(stbl, b"stss")?;
    if sync.is_empty() {
        for i in 0..samples { movie.sync.push(i); }
    } else {
        let n = mp4_box::table(sync, 4)?;
        let mut prev = 0;
        for i in 0..n {
            let number = word(sync, 8+4*i);
            if (i == 0 && number != 1) || number <= prev || number > samples { return None; }
            movie.sync.push(number-1);
            prev = number;
        }
    }
    Some(())
}

// The top-level scanner encounters mdat ranges in strictly ascending order.
fn media_end(ranges: &[(usize, usize)], offset: usize) -> Option<usize> {
    let mut lo = 0;
    let mut hi = ranges.len();
    while lo < hi {
        let mid = lo + (hi-lo)/2;
        if ranges[mid].0 <= offset { lo = mid+1; } else { hi = mid; }
    }
    if lo == 0 || offset >= ranges[lo-1].1 { return None; }
    Some(ranges[lo-1].1)
}

fn layout(stbl: &[u8], sizes: &[u8], video: bool, ranges: &[(usize,usize)], movie: &mut Movie) -> Option<()> {
    let samples = word(sizes, 8);
    let fixed = word(sizes, 4);
    let stsc = child(stbl, b"stsc")?;
    let runs = mp4_box::table(stsc, 12)?;
    let small = child(stbl, b"stco")?;
    let large = child(stbl, b"co64")?;
    if small.is_empty() == large.is_empty() { return None; }
    let chunks = if small.is_empty() { mp4_box::table(large, 8)? } else { mp4_box::table(small, 4)? };
    let mut sample = 0;
    // stsc first_chunk is 1-based and applies until the following entry.
    for r in 0..runs {
        let i = 8 + 12*r;
        let first = word(stsc, i);
        let per_chunk = word(stsc, i+4);
        let next = if r+1 == runs { chunks+1 } else { word(stsc, i+12) };
        if first == 0 || (r == 0 && first != 1) || first >= next || next > chunks+1
            || per_chunk == 0 || word(stsc, i+8) != 1 { return None; }
        for number in first..next {
            if per_chunk > samples-sample { return None; }
            let mut offset = if small.is_empty() { wide(large, 8*number) } else { word(small, 4+4*number) };
            let end = media_end(ranges, offset)?;
            if video || movie.aac {
                for p in sample..sample+per_chunk {
                    let size = if fixed == 0 { word(sizes, 12+p*4) } else { fixed };
                    if size == 0 || size > 32*1024*1024 || size > end-offset { return None; }
                    if video {
                        movie.pictures[p].offset = offset;
                        movie.pictures[p].size = size;
                    } else {
                        if size > 8192 { return None; }
                        movie.audio.push(Chunk { offset, size });
                    }
                    offset += size;
                }
            } else {
                let stride = 2 * movie.channels;
                if fixed == 0 {
                    for p in sample..sample+per_chunk {
                        if word(sizes, 12+p*4) != stride { return None; }
                    }
                } else if fixed != stride { return None; }
                let size = per_chunk * stride;
                if size > end-offset { return None; }
                movie.audio.push(Chunk { offset, size });
            }
            sample += per_chunk;
        }
    }
    if sample != samples { return None; }
    Some(())
}

fn track_index(track: &[u8], movie_scale: usize, ranges: &[(usize,usize)], movie: &mut Movie) -> Option<()> {
    let media = child(track, b"mdia")?;
    let handler = child(media, b"hdlr")?;
    if handler.len() < 12 { return None; }
    let video = &handler[8..12] == b"vide";
    if !video && &handler[8..12] != b"soun" { return Some(()); }
    let (scale, declared) = clock(child(media, b"mdhd")?)?;
    let stbl = child(child(media, b"minf")?, b"stbl")?;
    let ctts = child(stbl, b"ctts")?;
    if !child(stbl, b"stz2")?.is_empty() { return None; }
    description(child(stbl, b"stsd")?, video, scale, movie)?;
    let sizes = child(stbl, b"stsz")?;
    if sizes.len() < 12 || word(sizes, 0) != 0 { return None; }
    let fixed = word(sizes, 4);
    let count = word(sizes, 8);
    if count == 0 || ((video || movie.aac) && count > mp4_box::MAX_ENTRIES) { return None; }
    let bytes = if fixed == 0 { count * 4 } else { 0 };
    if sizes.len()-12 != bytes { return None; }
    let stts = child(stbl, b"stts")?;
    let duration = timeline(stts, video, count, movie)?;
    let origin = if ctts.is_empty() {
        if duration != declared { return None; }
        0i64
    } else {
        if !video || movie.codec < 5 { return None; }
        composition(ctts, duration, movie)?
    };
    let (start, playable) = edit(track, movie_scale, scale, duration, !video && movie.aac, origin)?;
    // FFmpeg can count an extra frame in mdhd for reordered video, even when
    // the CTTS bias changes later in the track. Accept only one whole frame
    // of initial delay, with a matching full-length edit and gapless CFR PTS.
    if duration != declared {
        if movie.order.is_empty() || !video || ctts[0] != 0 || word(stts, 4) != 1 { return None; }
        let step = word(stts, 12);
        if start < step || declared != duration + step { return None; }
        for i in 0..count {
            if movie.pictures[movie.order[i]].pts != i * step { return None; }
        }
    }
    if video {
        if movie.codec >= 5 { sync_samples(stbl, count, movie)?; }
        movie.scale = scale;
        movie.duration = duration;
    } else if movie.aac {
        movie.priming = start;
        movie.audio_frames = playable;
    }
    layout(stbl, sizes, video, ranges, movie)
}

pub fn parse(file: &mut File, length: usize) -> Option<Movie> {
    let mut pos = 0;
    let mut ranges = Vec::new();
    let mut moov = Vec::new();
    let mut boxes = 0;
    let mut header = [0u8; 16];
    while pos < length {
        if boxes >= 4096 || length-pos < 8 { return None; }
        boxes += 1;
        read_at(file, pos, &mut header[..8])?;
        if word(&header, 0) == 1 {
            if length-pos < 16 { return None; }
            read_at(file, pos+8, &mut header[8..])?;
        }
        let (h, n) = mp4_box::extent(&header, length-pos)?;
        let tag = &header[4..8];
        if tag == b"moof" { return None; }
        if tag == b"mdat" {
            if n > h { ranges.push((pos+h, pos+n)); }
        } else if tag == b"moov" {
            if !moov.is_empty() || n == h || n-h > MAX_MOOV { return None; }
            moov.resize(n-h, 0u8);
            read_at(file, pos+h, &mut moov)?;
        }
        pos += n;
    }
    if ranges.is_empty() || moov.is_empty() || !child(&moov, b"mvex")?.is_empty() { return None; }
    let mut movie = Movie::empty();
    let mvhd = child(&moov, b"mvhd")?;
    let movie_scale = if mvhd.is_empty() { 0 } else { clock(mvhd)?.0 };
    pos = 0;
    while pos < moov.len() {
        let (h, n) = mp4_box::extent(&moov[pos..], moov.len()-pos)?;
        if &moov[pos+4..pos+8] == b"trak" {
            track_index(&moov[pos+h..pos+n], movie_scale, &ranges, &mut movie)?;
        }
        pos += n;
    }
    if movie.pictures.is_empty() { return None; }
    Some(movie)
}
