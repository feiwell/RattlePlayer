//! Independent Rust checks of the executable portion of src/bits.rt.
use crate::bits::Bits;

#[test]
fn every_two_byte_word() {
    for word in 0..=u16::MAX {
        let input = word.to_be_bytes();
        let mut stream = Bits::new(&input);
        for index in 0..16 {
            assert_eq!(stream.left(), 16-index);
            assert_eq!(stream.bit(), Some(word & (0x8000 >> index) != 0));
        }
        assert_eq!(stream.bit(), None);
        assert_eq!(stream.pos, 16);
        stream.pos = 0;
        assert_eq!(stream.take(16), Some(word as usize));
        assert_eq!(stream.pos, 16);
        assert_eq!(stream.left(), 0);
    }
}

#[test]
fn offsets_widths_and_truncation() {
    for word in [0, u64::MAX, 0x070e_1c38_70e0_c183, 0xf6e3_8e12_4a00_3695] {
        let bytes = word.to_be_bytes();
        for len in 0..=bytes.len() {
            let view = &bytes[..len];
            for start in 0..=len*8 {
                for n in 0..=33 {
                    let mut s = Bits { data: view, pos: start };
                    let actual = s.take(n);
                    if n > 32 || start+n > len*8 {
                        assert_eq!((actual, s.pos), (None, start));
                    } else {
                        let expected = if n == 0 { 0 } else { (word >> (64-start-n)) & ((1u64 << n) - 1) };
                        assert_eq!((actual, s.pos), (Some(expected as usize), start+n));
                    }
                    assert_eq!(s.left(), len*8-s.pos);
                    assert_eq!(s.data, view);
                    let before = s.pos;
                    assert_eq!(s.align(), Some(()));
                    assert_eq!(s.pos, before.div_ceil(8)*8);
                }
            }
        }
    }
}

#[test]
fn out_of_bounds_cursor_is_total() {
    for start in [17usize, 24, usize::MAX-1, usize::MAX] {
        let mut s = Bits { data: &[0xff, 0], pos: start };
        assert_eq!(s.left(), 0);
        assert_eq!(s.take(0), Some(0));
        assert_eq!(s.bit(), None);
        assert_eq!(s.take(1), None);
        assert_eq!(s.take(usize::MAX), None);
        assert_eq!(s.align().is_some(), start % 8 == 0);
        assert_eq!(s.pos, start);
    }
}

#[test]
fn exp_golomb_code_lengths_and_signs() {
    for zeros in 0..=31 {
        let base = 1usize << zeros;
        for suffix in [0, base/2, base-1] {
            let code = base-1+suffix;
            let bits = 2*zeros + 1;
            // Right-aligned valid word with no padding after the suffix.
            let raw = ((code + 1) as u64).to_be_bytes();
            let mut s = Bits { data: &raw, pos: 64-bits };
            assert_eq!(s.ue(), Some(code));
            assert_eq!(s.pos, 64);
            s.pos = 64-bits;
            let signed = if code % 2 == 1 { code.div_ceil(2) as i32 } else { -((code/2) as i32) };
            assert_eq!(s.se(), Some(signed));
            assert_eq!(s.pos, 64);
        }
    }
}

#[test]
fn exp_golomb_all_two_byte_prefixes() {
    for word in 0..=u16::MAX {
        let input = word.to_be_bytes();
        let mut s = Bits::new(&input);
        let width = 2 * (word.leading_zeros() as usize) + 1;
        let expected = (width <= 16).then(|| (word >> (16-width)) as usize - 1);
        let end = if expected.is_some() { width } else { 0 };
        assert_eq!((s.ue(), s.pos), (expected, end));
        s.pos = 0;
        let signed = expected.map(|u| if u % 2 == 1 { u.div_ceil(2) as i32 } else { -((u/2) as i32) });
        assert_eq!((s.se(), s.pos), (signed, end));
    }
}

#[test]
fn exp_golomb_rejection_never_consumes_a_partial_word() {
    // Unaligned starts, the whole 31-zero prefix plus only part of its
    // suffix, 32 or more leading zeroes and a cursor beyond the buffer.
    let long = [0u8, 0, 0, 0, 0xff, 0xff, 0xff, 0xff, 0xff];
    for (view, pos) in [(&long[..0], 0), (&long[..4], 1), (&long[..5], 1),
                        (&long[..7], 1), (&long[..], 0), (&long[..], usize::MAX)] {
        let mut s = Bits { data: view, pos };
        assert_eq!((s.ue(), s.pos), (None, pos));
        assert_eq!((s.se(), s.pos), (None, pos));
    }
}
