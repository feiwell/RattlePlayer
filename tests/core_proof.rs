//! Independent runtime checks of production functions with Rattle contracts.
use crate::bits::Bits;
use crate::video_color::vui_prefix;

#[test]
fn vui_optional_fields_and_truncated_prefixes() {
    // Pack prefixes independently, starting at arbitrary bit offsets. In
    // particular, 255 is followed by both 16-bit extended SAR fields.
    for (aspect, sar) in [("0", (0, 0, 0)), ("100000001", (1, 0, 0)),
                          ("11111111100000000000010110000000000001100", (255, 11, 12))] {
        for overscan in ["0", "10", "11"] {
            for full in [0u8, 1] {
                for (signal, expected) in [
                    ("0".to_owned(), [None; 4]),
                    (format!("1101{full}0"), [Some(full), None, None, None]),
                    (format!("1101{full}1{:08b}{:08b}{:08b}", 9, 16, 6),
                        [Some(full), Some(9), Some(16), Some(6)]),
                ] {
                    let prefix = format!("{aspect}{overscan}{signal}");
                    for n in 0..=prefix.len() {
                        let mut data = [0u8; 10];
                        let pos = data.len()*8 - n;
                        for (j, bit) in prefix.bytes().take(n).enumerate() {
                            data[(pos+j)/8] |= (bit-b'0') << (7-(pos+j)%8);
                        }
                        let mut cursor = Bits { data: &data, pos };
                        if n == prefix.len() {
                            assert_eq!(vui_prefix(&mut cursor), Some((expected, sar)));
                            assert_eq!(cursor.left(), 0);
                        } else {
                            assert_eq!(vui_prefix(&mut cursor), None);
                            assert_eq!(cursor.pos, pos);
                        }
                    }
                }
            }
        }
    }
}

#[test]
fn volume_s16_and_extreme_quantization() {
    for sample in i16::MIN..=i16::MAX {
        for percent in [0, 1, 5, 23, 50, 99, 100, 255] {
            let wide = sample as i32 * (percent as i32).min(100);
            let biased = wide + 50 * wide.signum();
            assert_eq!(pcm_gain::scale(sample, percent), (biased / 100) as i16);
        }
    }
    let half = 1i64 << 39;
    for q in [-32769i64, -32768, -1, 0, 1, 32767, 32768] {
        for rem in [-half-1, -half, -half+1, 0, half-1, half, half+1] {
            let x = (q << 40)+rem;
            let ref_value = ((x as i128 + x.signum() as i128 * half as i128) / (1i128 << 40))
                .clamp(-32768, 32767);
            assert_eq!(quantize::s16(x), ref_value as i16);
        }
    }
    assert_eq!(quantize::s16(i64::MIN), i16::MIN);
    assert_eq!(quantize::s16(i64::MAX), i16::MAX);
}

#[test]
fn pcm_buffer_scales_both_bytes_and_rejects_partial_words() {
    for n in 0..=3840 {
        let mut buf: Vec<u8> = (0..n).map(|i| (i*71 + n*11) as u8).collect();
        let mut expected = buf.clone();
        let level = (n % 137) as u8;
        if n % 2 == 0 {
            for pair in expected.chunks_exact_mut(2) {
                let v = i16::from_le_bytes([pair[0], pair[1]]) as i32 * i32::from(level.min(100));
                pair.copy_from_slice(&(((v + 50*v.signum())/100) as i16).to_le_bytes());
            }
        }
        assert_eq!(pcm_gain::apply(&mut buf, level), n % 2 == 0);
        assert_eq!(buf, expected);
    }
}

#[test]
fn mono_expansion_preserves_tail_and_rejects_partial_frames() {
    for n in 0..=128 {
        let original: Vec<_> = (0..n).map(|i| (i*127) as u8).collect();
        for read in (0..=n+1).chain([usize::MAX]) {
            let mut buf = original.clone();
            let accepted = read%2 == 0 && read <= n/2;
            assert_eq!(mono_pcm::expand(&mut buf, read), accepted);
            if accepted {
                for i in 0..read/2 {
                    assert_eq!(buf[4*i..4*i+4], original[2*i..2*i+2].repeat(2));
                }
                assert_eq!(buf[2*read..], original[2*read..]);
            } else {
                assert_eq!(buf, original);
            }
        }
    }
}

#[test]
fn fir_window_and_seek_agree_at_every_supported_rate() {
    for rate in [8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 88200, 96000] {
        let f = crate::audio::Filter::new(rate).unwrap();
        let total = 3 * f.block + 7;
        for target in [0, 1, 31, f.block-1, f.block, total-1, total, usize::MAX] {
            let (mut pos, mut next) = audio_window::seek(total, target, f.quantum, rate).unwrap();
            let origin = pos;
            let mut produced = 0;
            while pos < total {
                let (count, begin, end) = audio_window::window(total, pos, f.block, rate, pos != origin).unwrap();
                assert_eq!(audio_window::bytes(begin, end, 8), Some((end-begin)*8));
                next += end-begin;
                pos += count;
                produced += audio_window::output_frames(count, rate).unwrap();
                assert_eq!(next, if rate == 48000 { pos } else { total.min(pos+32) });
            }
            assert_eq!(produced, ((total-origin)*48000).div_ceil(rate));
        }
    }
    assert_eq!(audio_window::byte_offset(usize::MAX-8, 1, 8), Some(usize::MAX));
    assert_eq!(audio_window::byte_offset(usize::MAX-7, 1, 8), None);
    assert_eq!(audio_window::byte_offset(0, usize::MAX, 2), None);
}

#[test]
fn planar_cache_bounds() {
    for (w, h) in [(2, 2), (174, 98), (1920, 1080), (3840, 2160), (4096, 2160)] {
        for codec in [5, 6, 7] {
            let n = w*h*3 / if codec==7 { 1 } else { 2 };
            assert_eq!(frame_layout::layout(w, h, codec, false), Some((n, 1)));
            assert_eq!(frame_layout::layout(w, h, codec, true), Some((n, (67108864/n).min(18))));
        }
    }
    for (w, h, c) in [(2, 2, 4), (0, 2, 6), (1, 2, 7), (4098, 2160, 7), (2, usize::MAX, 5)] {
        assert_eq!(frame_layout::layout(w, h, c, true), None);
    }
}
