//! Compare the contracted FIR kernel with a wider, independent accumulator.
use fir_dot::Kernel;

const LIMIT: i32 = 1 << 25;

fn reference(frames: &[(i32, i32)], taps: &[i32; 64]) -> (i64, i64) {
    assert_eq!(frames.len(), taps.len());
    let total = frames.iter().zip(taps).fold((0i128, 0i128), |(l, r), (&(x, y), &c)| {
        (l + x as i128 * c as i128, r + y as i128 * c as i128)
    });
    assert!(total.0.abs() <= 1 << 62 && total.1.abs() <= 1 << 62);
    (total.0 as i64, total.1 as i64)
}

#[test]
fn kernel_rejects_bad_taps_at_every_position() {
    for index in 0..64 {
        for c in [i32::MIN, -LIMIT-1, -LIMIT, 0, LIMIT, LIMIT+1, i32::MAX] {
            let mut taps = [0; 64];
            taps[index] = c;
            assert_eq!(Kernel::new(taps).is_some(), (-LIMIT..=LIMIT).contains(&c));
        }
    }
}

#[test]
fn dot_reaches_both_signed_bounds_and_preserves_q31() {
    let pairs = [(i32::MIN, i32::MAX); 64];
    for weight in [-LIMIT, -1, 0, 1, LIMIT] {
        let taps = [weight; 64];
        let kernel = Kernel::new(taps).unwrap();
        assert_eq!(kernel.dot(&pairs, 0), Some(reference(&pairs, &taps)));
    }
    let signal = [(i32::MIN, i32::MIN); 64];
    for (weight, limit) in [(-LIMIT, 1i64 << 62), (LIMIT, -(1i64 << 62))] {
        let kernel = Kernel::new([weight; 64]).unwrap();
        assert_eq!(kernel.dot(&signal, 0), Some((limit, limit)));
    }
}

#[test]
fn dot_base_limits_and_channel_order() {
    let mut stream = [(0, 0); 128];
    for (i, pair) in stream.iter_mut().enumerate() {
        *pair = (i as i32 + 1, -(i as i32) - 1000);
    }
    for j in 0..64 {
        let mut taps = [0; 64];
        taps[j] = 1;
        let kernel = Kernel::new(taps).unwrap();
        for base in 0..=64 {
            let pair = stream[base+j];
            assert_eq!(kernel.dot(&stream[..base+64], base), Some((pair.0 as i64, pair.1 as i64)));
            assert_eq!(kernel.dot(&stream[..base+63], base), None);
        }
        for base in [65, 128, 129, usize::MAX - 63, usize::MAX] {
            assert_eq!(kernel.dot(&stream, base), None);
        }
        assert_eq!(kernel.dot(&[], 0), None);
    }
}

#[test]
fn dot_mixed_sign_and_unaligned_windows() {
    let mut state = 0x60913573u32;
    let mut next = || {
        state = state.wrapping_mul(1664525).wrapping_add(1013904223);
        state
    };
    let stream: Vec<_> = (0..1983).map(|_| (next() as i32, next() as i32)).collect();
    for base in 0..=stream.len()-64 {
        let taps = std::array::from_fn(|_| (next() >> 6) as i32 - LIMIT);
        let expected = reference(&stream[base..base+64], &taps);
        assert_eq!(Kernel::new(taps).unwrap().dot(&stream, base), Some(expected));
    }
}

#[test]
fn every_generated_phase_preserves_half_lsb_and_extremes() {
    // A complete block visits every generated phase. A constant signal
    // must retain its level through the Q24 kernel and final S16 rounding.
    for rate in [8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 88200, 96000] {
        let filter = crate::audio::Filter::new(rate).unwrap();
        let frames = (filter.block * 48000).div_ceil(rate);
        for (signal, expected) in [
            ((32767, -32767), (0i16, 0i16)),
            ((32768, -32768), (1, -1)),
            ((32769, -32769), (1, -1)),
            ((i32::MIN, i32::MAX), (i16::MIN, i16::MAX)),
        ] {
            let input = vec![signal; filter.block + if rate == 48000 { 0 } else { 63 }];
            let mut output = vec![0x5a; frames*4+8];
            let n = filter.convert(&input, filter.block, rate, &mut output);
            assert_eq!(n, frames*4);
            let pair = [expected.0.to_le_bytes(), expected.1.to_le_bytes()].concat();
            assert_eq!(output[..n], pair.repeat(frames), "rate {rate}, input {signal:?}");
            assert_eq!(output[n..], [0x5a; 8]);
        }
    }
}
