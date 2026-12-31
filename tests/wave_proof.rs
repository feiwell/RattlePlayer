//! Independent RIFF and fmt construction for the contracted WAV parser.
use wave_layout::{chunk, format, frames, supported_rate};

const RATES: [u32; 11] = [8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 88200, 96000];

fn header(rate: u32, channels: u16, bits: u16, code: u16, mask: Option<u32>) -> Vec<u8> {
    let stride = channels * (bits / 8);
    let mut raw = Vec::new();
    let tag = if mask.is_some() { 0xfffe } else { code };
    raw.extend(tag.to_le_bytes());
    raw.extend(channels.to_le_bytes());
    raw.extend(rate.to_le_bytes());
    raw.extend((rate * stride as u32).to_le_bytes());
    raw.extend(stride.to_le_bytes());
    raw.extend(bits.to_le_bytes());
    if let Some(mask) = mask {
        raw.extend(22u16.to_le_bytes());
        raw.extend(bits.to_le_bytes());
        raw.extend(mask.to_le_bytes());
        raw.extend((code as u32).to_le_bytes());
        raw.extend([0, 0, 16, 0, 128, 0, 0, 170, 0, 56, 155, 113]);
    }
    raw
}

#[test]
fn fmt_rates_channels_widths_and_masks() {
    for rate in 0..=96001 {
        assert_eq!(supported_rate(rate as usize), RATES.contains(&rate));
    }
    assert!(!supported_rate(usize::MAX));
    for rate in RATES {
        for channels in 0..=3 {
            for bits in [0, 8, 12, 16, 20, 24, 32, 64] {
                for code in [0, 1, 2, 3, 6, 0xfffe, 0xffff] {
                    for mask in [None, Some(0), Some(1), Some(2), Some(3), Some(4), Some(u32::MAX)] {
                        let bytes = header(rate, channels, bits, code, mask);
                        let width = bits as usize / 8;
                        let kind = matches!((code, bits), (1, 8 | 16 | 24 | 32) | (3, 32));
                        let layout = matches!((channels, mask),
                            (1, None | Some(0 | 4)) | (2, None | Some(0 | 3)));
                        let expected = (kind && layout)
                            .then_some((rate as usize, width, width * channels as usize, code == 3));
                        assert_eq!(format(&bytes, bytes.len()), expected,
                            "{rate} Hz {channels} ch {bits} bits tag {code} mask {mask:?}");
                    }
                }
            }
        }
    }
}

#[test]
fn fmt_lengths_and_extension_fields() {
    let expected = Some((44100, 3, 6, false));
    for mask in [None, Some(3)] {
        let mut raw = header(44100, 2, 24, 1, mask);
        let minimum = raw.len();
        raw.resize(48, 0x5a);
        for size in (0..=48).chain([0xffffffff, 0x100000000, usize::MAX]) {
            for length in 0..=48 {
                let valid = (minimum..=0xffffffff).contains(&size) && length >= size.min(40);
                assert_eq!(format(&raw[..length], size), if valid { expected } else { None });
            }
        }
    }
    let mut raw = header(44100, 2, 24, 1, Some(3));
    for i in 0..raw.len() {
        for bit in 0..8 {
            raw[i] ^= 1 << bit;
            assert_eq!(format(&raw, raw.len()), None, "accepted bit {bit} change at byte {i}");
            raw[i] ^= 1 << bit;
        }
    }
    for extra in [0u16, 21, 22, 23, 65535] {
        raw[16..18].copy_from_slice(&extra.to_le_bytes());
        for size in [40, 41, 65552, 65553] {
            let valid = extra >= 22 && extra as usize + 18 <= size;
            assert_eq!(format(&raw, size), if valid { expected } else { None });
        }
    }
}

#[test]
fn riff_payload_padding_and_endpoints() {
    // Work from absolute file positions with wider arithmetic than the reader.
    for total in (0..=60).chain([0xffffffff, 0x100000000, usize::MAX]) {
        let eof = total as u128 + 8;
        for left in (0..=64).chain([0xffffffff - 12, 0xffffffff - 11, usize::MAX]) {
            for size in (0..=64).chain([left, usize::MAX]) {
                for is_data in [false, true] {
                    let mut expected = None;
                    if total <= 0xffffffff && left as u128 + 20 <= eof {
                        let start = eof - left as u128;
                        let end = start + size as u128;
                        let pad = if end == eof && is_data { 0 } else { size & 1 };
                        let next = end + pad as u128;
                        if next <= eof {
                            expected = Some((start as usize, pad, (eof-next) as usize));
                        }
                    }
                    assert_eq!(chunk(total, left, size, is_data), expected);
                }
            }
        }
    }
}

#[test]
fn wave_rejects_empty_or_partial_frames() {
    for stride in (0..=9).chain([usize::MAX]) {
        for size in (0..=129).chain([0xfffffffe, 0xffffffff, 0x100000000, usize::MAX]) {
            let valid = (1..=8).contains(&stride) && (1..=0xffffffff).contains(&size)
                && size % stride == 0;
            assert_eq!(frames(size, stride), valid.then(|| size / stride));
        }
    }
}
