// Trusted non-interactive WAV files. Keep the first packet, the short
// tail and all controls on the ordinary Track::render path.
use super::{emit, Filter, Format, Source, Track, MAX_INPUT, MAX_OUTPUT, OVERLAP};
use std::io::{Read, Seek, SeekFrom};

const WORKERS: usize = 6;
const BATCH: usize = WORKERS * 96;

fn convert(raw: &[u8], format: &Format, filter: &Filter, rate: usize,
           history: &[(i32,i32)], mut at: usize, output: &mut [u8], packet: usize) -> bool {
    let mut input = [(0i32,0i32); MAX_INPUT];
    let stride = format.stride;
    let step = filter.block*stride;
    if at == 0 {
        input[..OVERLAP].copy_from_slice(history);
    } else if !format.decode(&raw[at-OVERLAP*stride..at], &mut input[..OVERLAP]) {
        return false;
    }
    let n = OVERLAP+filter.block;
    for buf in output.chunks_mut(packet) {
        if !format.decode(&raw[at..at+step], &mut input[OVERLAP..n])
            || filter.convert(&input,filter.block,rate,buf) != packet { return false; }
        input.copy_within(filter.block..n,0);
        at += step;
    }
    true
}

// Some(false) reports a write failure. None asks the caller to replay
// from the first uncommitted packet if a read, decode or worker failed.
pub(super) fn run(track: &mut Track) -> Option<bool> {
    let Source::Wave(Some(file),_,format) = &mut track.source else { return None; };
    // A path can designate a pipe, which cannot be rewound for serial replay.
    if file.seek(SeekFrom::Current(0)).is_err() { return Some(true); }
    let rate = track.rate;
    let filter = &track.filter;
    let block = filter.block;
    let format = &*format;
    let stride = format.stride;
    if block < OVERLAP || block+OVERLAP > MAX_INPUT || stride == 0 || stride > 8 { return None; }
    let packet = audio_window::output_frames(block,rate)?*4;
    let tail = track.tail.as_mut()?;
    let mut raw = Vec::new();
    let mut pcm = Vec::new();
    loop {
        // One RIGHT-frame lookahead is already in the previous packet.
        // Exclude the last partial block and any packet touching file end.
        let count = ((track.frames-track.position).saturating_sub(audio_window::RIGHT)/block).min(BATCH);
        if count < WORKERS { return Some(true); }
        let n = count*block*stride;
        raw.resize(n,0);
        file.read_exact(&mut raw).ok()?;
        pcm.resize(count*packet,0);
        let span = (count+WORKERS-1)/WORKERS;
        let mut parts = Vec::new();
        for (i,dst) in pcm.chunks_mut(span*packet).enumerate() {
            parts.push((i*span*block*stride,dst,false));
        }
        let (primary,others) = parts.split_at_mut(1);
        let bytes = &raw[..];
        let history = &tail[..];
        std::thread::scope(|s| {
            for p in others {
                let start = std::thread::Builder::new().spawn_scoped(s, move || {
                    p.2 = convert(bytes,format,filter,rate,history,p.0,p.1,packet);
                });
                if start.is_err() { return; }
            }
            let p = &mut primary[0];
            p.2 = convert(bytes,format,filter,rate,history,p.0,p.1,packet);
        });
        if !parts.iter().all(|p| p.2) { return None; }
        drop(parts);
        if !format.decode(&raw[n-OVERLAP*stride..],tail) { return None; }
        for bytes in pcm.chunks(MAX_OUTPUT*4*8) {
            if !emit(bytes) { return Some(false); }
        }
        track.position += count*block;
    }
}
