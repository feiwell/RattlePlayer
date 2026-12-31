//! Check POC by choosing the closest representable value independently of
//! the production implementation's wrap thresholds. Break ties forward.
use hevc_order::{fits, order, reference};

#[test]
fn order_uses_nearest_cycle() {
    for bits in 4..=16 {
        let period = 1i64 << bits;
        for anchor in [i32::MIN, -1_000_000_000, -65536, -17, -1, 0, 1, 15, 16, 128,
                       255, 65535, 1_000_000_000, i32::MAX] {
            let a = anchor as i64;
            for idx in [0, 1, period/2, period-1, a.rem_euclid(period),
                        (a+period/2).rem_euclid(period), (a+period/2+1).rem_euclid(period)] {
                let cycle = a.div_euclid(period);
                let nearest = (cycle-1..=cycle+1).map(|k| k*period+idx)
                    .min_by_key(|p| ((p-a).abs(), -*p)).unwrap();
                let value = (nearest.abs() <= 1_000_000_000).then_some(nearest as i32);
                assert_eq!(order(Some(anchor), idx as usize, bits, 1), value);
                assert_eq!(order(Some(anchor), idx as usize, bits, 21), value);
                assert_eq!(order(None, idx as usize, bits, 21), Some(idx as i32));
                assert_eq!(order(None, idx as usize, bits, 1), None);
                for kind in [19, 20] {
                    assert_eq!(order(Some(anchor), idx as usize, bits, kind), Some(0));
                    assert_eq!(order(None, period as usize, bits, kind), None);
                }
            }
        }
    }
    for bits in [0, 3, 17, 64, usize::MAX] {
        assert_eq!(order(Some(0), 0, bits, 1), None);
    }
}

#[test]
fn two_reference_lists_and_explicit_remapping() {
    for a in 0..=9 {
        for b in 0..=9 {
            let past: Vec<_> = (0..a).collect();
            let future: Vec<_> = (10..10+b).collect();
            for list in [0, 1, 2] {
                let sets = if list == 0 { [&past,&future] } else { [&future,&past] };
                let candidates: Vec<_> = sets.into_iter().flatten().copied().collect();
                for rank in (0..15).chain([usize::MAX]) {
                    for remap in [None, Some(0), Some(a), Some(b), Some(8), Some(usize::MAX)] {
                        let want = if (1..=8).contains(&(a+b)) && list < 2 {
                            candidates.get(remap.unwrap_or(rank % (a+b))).copied()
                        } else { None };
                        assert_eq!(reference(list, &past, &future, rank, remap), want);
                    }
                }
            }
        }
    }
}

#[test]
fn budget_counts_the_current_picture() {
    for kept in (0..=17).chain([usize::MAX]) {
        for capacity in 0..=17 {
            for (w,h) in [(4096,2160), (3840,2160), (4096,1024), (4096,1025), (1,1),
                          (4097,1), (2,2161), (0,1), (1,0), (usize::MAX, usize::MAX)] {
                let expected = kept < capacity && capacity <= 16 && (1..=4096).contains(&w)
                    && (1..=2160).contains(&h) && (kept + 1) * w * h * 4 <= (256 << 20);
                assert_eq!(fits(kept, capacity, w, h), expected);
            }
        }
    }
}
