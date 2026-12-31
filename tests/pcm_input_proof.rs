//! Validate the projected production Q31 decoder against an integer oracle.

fn reference(bytes: &[u8]) -> i32 {
    let bits = bytes.len()*8;
    let raw = bytes.iter().rev().fold(0i64, |v, &b| v*256+i64::from(b));
    let signed = if bits == 8 { raw-128 }
                 else if raw >= 1 << (bits-1) { raw-(1 << bits) }
                 else { raw };
    i32::try_from(signed * (1i64 << (32-bits))).unwrap()
}

fn compare(raw: &[u8], width: usize, channels: usize) {
    let stride = width * channels;
    let marker = (0x1234, -0x5678);
    let mut frames = vec![marker; raw.len()/stride+2];
    let end = frames.len()-1;
    assert!(pcm_input::decode(raw, width, stride, &mut frames[1..end]));
    assert_eq!((frames[0], frames[end]), (marker, marker));
    for (chunk, &got) in raw.chunks_exact(stride).zip(&frames[1..end]) {
        let first = reference(&chunk[..width]);
        let last = reference(&chunk[stride-width..]);
        assert_eq!(got, (first, last), "width {width} bytes {chunk:?}");
    }
}

#[test]
fn every_8_and_16_bit_pcm_code_in_each_channel() {
    for width in [1, 2] {
        for channels in [1, 2] {
            let mut raw = vec![];
            for n in 0..1u32 << (width*8) {
                raw.extend_from_slice(&n.to_le_bytes()[..width]);
                if channels == 2 { raw.extend_from_slice(&(!n).to_le_bytes()[..width]); }
            }
            compare(&raw, width, channels);
        }
    }
}

#[test]
fn high_depth_sign_extension_low_bits_and_fir_block_lengths() {
    for width in [3, 4] {
        let sign = 1u32 << (width*8-1);
        let edge = [0, 1, 2, 255, 256, 65535, 65536, sign-1, sign, sign+1, u32::MAX-1, u32::MAX];
        let mut state = 16u32;
        for channels in [1, 2] {
            for count in [0, 1, 2, 31, 32, 63, 64, 959, 960, 961, 1920, 1983, 8193] {
                let mut raw = vec![];
                for i in 0..count*channels {
                    state = state.wrapping_mul(1664525).wrapping_add(1013904223);
                    let value = edge.get(i).copied().unwrap_or(state);
                    raw.extend_from_slice(&value.to_le_bytes()[..width]);
                }
                compare(&raw, width, channels);
            }
        }
    }
}

#[test]
fn reject_bad_layout_before_writing_any_pcm() {
    let raw: Vec<_> = (0..=65).map(|i| (i*29+13) as u8).collect();
    for width in (0..=5).chain([usize::MAX/2+1, usize::MAX]) {
        for stride in (0..=9).chain([usize::MAX/2+1, usize::MAX]) {
            for n in 0..=8 {
                for bytes in 0..=raw.len() {
                    let valid = (1..=4).contains(&width) && (stride == width || stride == 2*width)
                        && bytes == n*stride;
                    let mut out = [(123, -456); 8];
                    let old = out;
                    assert_eq!(pcm_input::decode(&raw[..bytes], width, stride, &mut out[..n]), valid);
                    if !valid { assert_eq!(out, old); }
                }
            }
        }
    }
}
