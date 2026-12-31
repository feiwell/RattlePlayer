use super::*;

fn reader(data: &[u8], limit: usize) -> Bits {
    Bits { file: None, buf: data.to_vec(), sealed: true, index: 0, end: data.len(), offset: 0, byte: 0, left: 0,
           header: false, crc8: 0, crc16: 0, crc_table: crc_table(), limit }
}

// The slow path uses only the original bounded unary and suffix readers.
fn scalar(b: &mut Bits, out: &mut [i64], k: usize) -> Option<()> {
    for v in out {
        let q = b.unary(0xffffffffusize >> k)?;
        let code = ((q << k) | b.take(k)?) as i64;
        if code == 0xffffffff { return None; }
        *v = (code >> 1) ^ -(code & 1);
    }
    Some(())
}

fn frame_crc(data: &[u8]) -> u16 {
    let mut crc = 0u16;
    for &byte in data {
        crc ^= (byte as u16) << 8;
        for _ in 0..8 {
            crc = (crc << 1) ^ if crc & 0x8000 != 0 { 0x8005 } else { 0 };
        }
    }
    crc
}

#[test]
fn rice_alignment_limits_and_crc() {
    let mut state = 0x12345678u32;
    let mut data = [0u8; 512];
    for byte in &mut data {
        state = state.wrapping_mul(1664525).wrapping_add(1013904223);
        *byte = (state >> 24) as u8;
    }
    data[7..20].fill(0); // a unary prefix larger than the fast window
    for k in 0..=30 {
        for prefix in 0..8 {
            for limit in [1,2,3,4,5,12,29,63,221,512] {
                let mut slow = reader(&data,limit);
                let mut fast = reader(&data,limit);
                assert_eq!(slow.take(prefix), fast.take(prefix));
                for n in [1,2,7,3,41,25] {
                    let mut a = vec![0;n];
                    let mut b = vec![0;n];
                    let expected = scalar(&mut slow,&mut a,k);
                    let actual = fast.rice(&mut b,k);
                    assert_eq!(actual, expected, "rice {k} prefix {prefix} limit {limit}");
                    if actual.is_none() { break; }
                    assert_eq!(b,a);
                    assert_eq!((fast.index,fast.offset,fast.left), (slow.index,slow.offset,slow.left));
                    assert_eq!(fast.crc16,frame_crc(&data[..fast.index]));
                    assert_eq!(fast.take(3),slow.take(3));
                    if fast.offset == limit { break; }
                }
            }
        }
    }
}

#[test]
fn rice_rejects_reserved_sentinel() {
    // Three unary zeros and 30 one bits as the remainder give 0xffffffff.
    let mut b = reader(&[0x1f,0xff,0xff,0xff,0xff,0,0,0],8);
    assert_eq!(b.rice(&mut [0;1],30),None);
}
