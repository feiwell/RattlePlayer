//! Compare the verified HEVC arithmetic with the previous 4:2:0 table
//! implementation and signed Euclidean remainders.
fn table(qp: usize, offset: i32, depth: usize) -> usize {
    let bias = if depth == 10 { 12 } else { 0 };
    let value = qp.min(51+bias) as i64 - bias as i64 + i64::from(offset);
    let q = value.clamp(-(bias as i64), 57) as i32;
    let mapped = match q {
        ..=29 => q,
        30..=43 => [29, 30, 31, 32, 33, 33, 34, 34, 35, 35, 36, 36, 37, 37][(q-30) as usize],
        _ => q-6,
    };
    (mapped + bias as i32) as usize
}

#[test]
fn chroma_mapping_matches_the_complete_table_and_clips() {
    for depth in [0, 7, 8, 9, 10, 11, 12, usize::MAX] {
        let limit = if depth == 10 { 63 } else { 51 };
        for qp in (0..=65).chain([usize::MAX-1, usize::MAX]) {
            let mut previous = 0;
            for offset in [i32::MIN, i32::MIN+1].into_iter()
                    .chain(-80..=80).chain([i32::MAX-1, i32::MAX]) {
                let got = hevc_qp::chroma_qp(qp, offset, depth);
                assert_eq!(got, table(qp, offset, depth), "depth {depth}, qp {qp}, offset {offset}");
                assert!((previous..=limit).contains(&got));
                let next = hevc_qp::chroma_qp(qp.saturating_add(1), offset, depth);
                assert!(next == got || next == got+1);
                previous = got;
            }
        }
    }
}

#[test]
fn every_valid_qp_delta_and_rejection_edges() {
    let mut accepted = 0;
    for depth in [0, 7, 8, 9, 10, 11, 12, usize::MAX] {
        let period = if depth == 10 { 64usize } else { 52 };
        for qp in (0..=65).chain([usize::MAX-1, usize::MAX]) {
            for delta in (-33..=32).chain([i32::MIN, i32::MIN+1, i32::MAX-1, i32::MAX]) {
                let legal = match depth {
                    8 => qp < 52 && (-26..=25).contains(&delta),
                    10 => qp < 64 && (-32..=31).contains(&delta),
                    _ => false,
                };
                let expected = legal.then(|| (qp as i32 + delta).rem_euclid(period as i32) as usize);
                let got = hevc_qp::update(qp, delta, depth);
                assert_eq!(got, expected, "depth {depth}, qp {qp}, delta {delta}");
                if let Some(v) = got {
                    assert!(v < period);
                    assert_eq!(v, (qp as i32 + delta + period as i32) as usize % period);
                    accepted += 1;
                }
            }
        }
    }
    assert_eq!(accepted, 52*52 + 64*64);
}
