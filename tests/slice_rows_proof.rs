//! Cross-check HEVC row slices against an independent row ownership map.
use slice_rows::{picture, span};

// For WPP reconstruct each interval from its number of substreams.
// Otherwise find its endpoint by scanning the row origins. In both cases
// require exact continuity and single ownership, without calling span().
fn reference(w: usize, h: usize, log: usize, wpp: bool, plan: &[(usize, usize)]) -> bool {
    if !(1..=4096).contains(&w) || !(1..=2160).contains(&h) || !(4..=6).contains(&log) {
        return false;
    }
    let cols = ((w-1) >> log) + 1;
    let rows = ((h-1) >> log) + 1;
    let mut claimed = [false; 135];
    let mut cursor = 0;
    for (i, &(start, entries)) in plan.iter().enumerate() {
        if cursor >= rows || start != cursor*cols || entries >= rows { return false; }
        let end = if wpp {
            cursor + entries + 1
        } else {
            if entries != 0 { return false; }
            let next = plan.get(i+1).map_or(rows*cols, |next| next.0);
            let Some(r) = (cursor+1..=rows).find(|r| r*cols == next) else { return false; };
            r
        };
        if end > rows { return false; }
        for used in &mut claimed[cursor..end] {
            assert!(!*used);
            *used = true;
        }
        cursor = end;
    }
    claimed[..rows].iter().all(|&b| b)
}

#[test]
fn every_partition_of_small_pictures() {
    for log in 4..=6 {
        let side = 1usize << log;
        for cols in [1, 2, 7] {
            for rows in 1..=10 {
                let w = (cols-1)*side + 1;
                let h = rows*side - 1;
                for cuts in 0..1usize << (rows-1) {
                    for wpp in [false, true] {
                        let mut plan = Vec::new();
                        let mut first = 0;
                        for r in 1..=rows {
                            if r == rows || cuts & (1 << (r-1)) != 0 {
                                plan.push((first*cols, if wpp { r-first-1 } else { 0 }));
                                first = r;
                            }
                        }
                        assert!(picture(w, h, log, wpp, &plan));
                        let mut owners = vec![0u8; rows];
                        for i in 0..plan.len() {
                            let stop = plan.get(i+1).map_or(rows*cols, |next| next.0);
                            let (a, b) = span(w, h, log, plan[i].0, stop, wpp, plan[i].1).unwrap();
                            for count in &mut owners[a..b] { *count += 1; }
                            let saved = plan[i];
                            plan[i].1 += 1;
                            assert!(!picture(w, h, log, wpp, &plan));
                            // Duplicate the previous slice start, or lose the first row.
                            plan[i] = (if i == 0 { cols } else { plan[i-1].0 }, saved.1);
                            assert!(!picture(w, h, log, wpp, &plan));
                            plan[i] = saved;
                        }
                        assert!(owners.iter().all(|&n| n == 1));
                    }
                }
            }
        }
    }
}

#[test]
fn exhaustive_three_slice_addresses_and_offsets() {
    // 33 by 49 pixels gives 3 columns, 4 rows, 12 raster addresses.
    let mut plan = [(0, 0); 3];
    for a in 0..=13 {
        for b in 0..=13 {
            for c in 0..=13 {
                for encoded in 0..125 {
                    plan[0] = (a, encoded % 5);
                    plan[1] = (b, encoded / 5 % 5);
                    plan[2] = (c, encoded / 25);
                    for wpp in [false, true] {
                        assert_eq!(picture(33, 49, 4, wpp, &plan), reference(33, 49, 4, wpp, &plan),
                                   "wpp={wpp}, plan={plan:?}");
                    }
                }
            }
        }
    }
}

#[test]
fn maximum_partition_and_forbidden_plans() {
    let max = usize::MAX;
    for wpp in [false, true] {
        let mut plan: Vec<_> = (0..135).map(|i| (i*256, 0)).collect();
        assert!(picture(4096, 2160, 4, wpp, &plan));
        plan.push((34560, 0));
        assert!(!picture(4096, 2160, 4, wpp, &plan));
        assert!(!picture(4096, 2160, 4, wpp, &[]));
        for (w,h,k) in [(0,1,4), (1,0,4), (4097,1,4), (1,2161,4), (1,1,3), (1,1,7),
                        (max,1,4), (1,max,4), (1,1,max)] {
            assert!(!picture(w,h,k,wpp,&[(0,0)]));
        }
        for bad in [&[(0,max)][..], &[(0,0),(max,0)], &[(max-1,0),(max,0)],
                    &[(0,0),(512,0),(256,0)], &[(0,0),(257,0)], &[(0,0),(34560,0)]] {
            assert!(!picture(4096,2160,4,wpp,bad));
        }
    }
    assert!(picture(4096,2160,4,true,&[(0,134)]));
    assert!(!picture(4096,2160,4,true,&[(0,133)]));
    assert!(!picture(4096,2160,4,true,&[(0,135)]));
}
