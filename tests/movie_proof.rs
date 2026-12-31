//! Domain checks on the Rust projection of the movie bounds library.
use movie_bounds::{audio, compressed, frames, picture};

#[test]
fn movie_duration_uses_a_ceiling_and_preserves_headroom() {
    let max = usize::MAX;
    let wire = u32::MAX as usize;
    for scale in [0, 1, 24, 1001, 12288, 90000, 1000000, wire, wire + 1, max] {
        for rate in [0, 1, 8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100,
                     48000, 88200, 96000, 96001, max] {
            let headroom = (max - scale) / 96000;
            let last = ((wire as u128 * scale as u128) / rate.max(1) as u128).min(max as u128) as usize;
            for n in [0, 1, 2, 1000, 1001, 12288, 15000, headroom, headroom + 1,
                      last.saturating_sub(1), last, last.saturating_add(1), max] {
                let expected = if (1..=wire).contains(&scale) && (1..=96000).contains(&rate)
                    && n as u128 * 96000 + scale as u128 <= max as u128 {
                    let count = (n as u128 * rate as u128).div_ceil(scale as u128);
                    (1..=wire as u128).contains(&count).then_some(count as usize)
                } else { None };
                assert_eq!(frames(n, scale, rate), expected, "{n} {scale} {rate}");
            }
        }
    }
}

#[test]
fn movie_sample_spans_include_exact_eof_and_whole_pcm_frames() {
    let max = usize::MAX;
    let cap = 32 * 1024 * 1024;
    for offset in [0, 1, 4, 1024, max - 8192, max - 1, max] {
        for size in [0, 1, 2, 3, 4, 6, 8191, 8192, 8193, 8196, cap, cap + 1, max] {
            let end = offset.saturating_add(size);
            for file in [0, end.saturating_sub(1), end, max] {
                let inside = size > 0 && offset as u128 + size as u128 <= file as u128;
                for (pts, next, duration) in [(0, 0, 1), (0, 0, 0), (5, 6, 9), (6, 6, 9),
                                               (9, 0, 9), (max - 1, max - 1, max), (max, 0, max)] {
                    assert_eq!(picture(offset, size, file, pts, next, duration),
                               inside && size <= cap && (next..duration).contains(&pts));
                }
                for channels in [0, 1, 2, 3, 6, 7, max] {
                    let aligned = match channels {
                        1 => size & 1 == 0,
                        2 => size & 3 == 0,
                        _ => false,
                    };
                    assert_eq!(audio(offset, size, file, channels, false), inside && aligned);
                    assert_eq!(audio(offset, size, file, channels, true),
                               inside && (1..=6).contains(&channels) && size <= 8192);
                }
            }
        }
    }
}

#[test]
fn movie_compressed_tracks_cover_every_audible_sample() {
    let max = usize::MAX;
    for (ac3, unit) in [(false, 1024usize), (true, 1536)] {
        for count in [0usize, 1, 2, 19, 499999, 500000, 500001, max] {
            let end = count.saturating_mul(unit);
            for priming in [0, 1, unit - 1, unit, end.saturating_sub(1), end, max] {
                let available = end.saturating_sub(priming);
                for audible in [0, 1, unit, available, available.saturating_add(1), max] {
                    // Last audible frame must fall in an existing packet.
                    let expected = count <= 500000 && audible > 0 &&
                        (priming as u128 + audible as u128 - 1) / (unit as u128) < count as u128;
                    assert_eq!(compressed(count, priming, audible, ac3), expected);
                }
            }
        }
    }
}
