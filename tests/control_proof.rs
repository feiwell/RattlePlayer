//! Runtime cross-checks of the production Rattle control packet functions.
use control_packet::{status, target, track_id};

#[test]
fn playback_header_round_trips_all_fields() {
    let max = u32::MAX as usize;
    for (position, frames, rate) in [(0, 1, 1), (1, 1, 8000), (65535, 65536, 44100),
                                     (0x01234567, 0x89abcdef, 88200), (max, max, 96000)] {
        for n in (0..=3844).chain([65535, 65536, usize::MAX]) {
            for volume in [0, 65, 99, 100, 101, 255] {
                for flags in 0..4 {
                    let packet = status(position, frames, rate, n, volume, flags & 1 != 0, flags & 2 != 0);
                    if n > 3840 || n % 4 != 0 || volume > 100 {
                        assert_eq!(packet, None);
                        continue;
                    }
                    let raw = packet.unwrap();
                    let read = |start| u32::from_le_bytes(raw[start..start+4].try_into().unwrap()) as usize;
                    assert_eq!((read(0), read(4), read(8)), (position, frames, rate));
                    assert_eq!(u16::from_le_bytes([raw[12], raw[13]]) as usize, n);
                    assert_eq!((raw[14], raw[15]), (volume, flags));
                }
            }
        }
    }
}

#[test]
fn invalid_clocks_and_all_seek_keys() {
    let max = u32::MAX as usize;
    for (pos, frames, rate) in [(0, 0, 48000), (2, 1, 1), (0, max+1, 48000), (0, max, 0),
                                (0, max, 96001), (usize::MAX, usize::MAX, usize::MAX)] {
        assert_eq!(status(pos, frames, rate, 0, 100, false, false), None);
        for key in 0..=255 { assert_eq!(target(key, pos, frames, rate), None); }
    }
    for (pos, frames, rate) in [(0, 1, 1), (1, 1, 8000), (220499, 220501, 44100),
                                (220500, 220501, 44100), (220501, 220501, 44100),
                                (max, max, 96000)] {
        for key in 0..=255 {
            let expected = match key {
                b'a' => Some((pos as i64 - 5 * rate as i64).max(0) as usize),
                b'd' => Some(pos + 5*rate),
                b'0'..=b'9' => Some((frames as u64 * u64::from(key-b'0') / 10) as usize),
                _ => None,
            };
            assert_eq!(target(key, pos, frames, rate), expected);
        }
    }
}

#[test]
fn track_numbers_accept_only_positive_decimal_u32() {
    fn check(bytes: &[u8]) {
        let expected = std::str::from_utf8(bytes).ok()
            .filter(|s| s.as_bytes().iter().all(u8::is_ascii_digit))
            .and_then(|s| s.parse::<u32>().ok()).filter(|&n| n > 0).map(|n| n as usize);
        assert_eq!(track_id(bytes), expected);
    }
    for x in 0u16..=u16::MAX {
        check(&x.to_le_bytes());
        check(x.to_string().as_bytes());
    }
    for s in ["", "0", "000000", "00001", "0004294967295", "4294967296",
              "18446744073709551616", "1 ", "+1", "-1", "1.0", "１", "2\0", "٣"] {
        check(s.as_bytes());
    }
    let mut zeros = vec![b'0'; 65536];
    zeros.extend_from_slice(b"4294967295");
    check(&zeros);
    zeros.push(b'0');
    check(&zeros);
}
