// Pull protocol for --control: one initial status, then one response per key.
// Only '.' requests audio. Waiting for commands never advances the track.
use crate::read;
use crate::wave::{emit, Track};

fn payload(mut bytes: &mut [u8]) -> bool {
    while !bytes.is_empty() {
        let n = read(bytes);
        if n == 0 || n > bytes.len() {
            return false;
        }
        bytes = bytes.split_at_mut(n).1;
    }
    true
}

pub fn play(track: &mut Track) -> bool {
    let mut volume = 100u8;
    let mut muted = false;
    let mut paused = false;
    let mut pcm = [0u8; audio_window::MAX_OUTPUT * 4];
    let mut n = 0;
    let mut key = [0u8; 1];
    loop {
        // LE source frame position, length, sample rate, PCM bytes, volume, flags.
        let status = match control_packet::status(track.position, track.frames, track.rate,
                n, volume, paused, muted) {
            Some(packet) => packet,
            None => return false,
        };
        if !emit(&status) || !emit(&pcm[..n]) {
            return false;
        }
        if track.position == track.frames {
            return true;
        }
        if read(&mut key) != 1 {
            return false;
        }
        n = 0;
        match key[0] {
            b'q' => return true,
            b' ' => paused = !paused,
            b'm' => muted = !muted,
            b'+' => volume = (volume + 5).min(100),
            b'-' => volume = volume.saturating_sub(5),
            b'v' => {
                let mut value = [0u8; 1];
                if !payload(&mut value) || value[0] > 100 {
                    return false;
                }
                volume = value[0];
            }
            b'j' => {
                let mut value = [0u8; 4];
                if !payload(&mut value) || !track.seek(u32::from_le_bytes(value) as usize) {
                    return false;
                }
            }
            b'.' => {
                if !paused {
                    n = track.render(&mut pcm);
                    if n == 0 {
                        return false;
                    }
                    let level = if muted { 0 } else { volume };
                    if level != 100 && !pcm_gain::apply(&mut pcm[..n], level) { return false; }
                }
            }
            key => {
                let target = match control_packet::target(key, track.position, track.frames, track.rate) {
                    Some(pos) => pos,
                    None => return false,
                };
                if !track.seek(target) {
                    return false;
                }
            }
        }
    }
}
