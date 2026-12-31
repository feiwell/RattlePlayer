//! Exercise both the general search contract and the stricter sync-index check.
use cue_search::{ordered, upper_bound};

#[test]
fn all_short_cue_lists_including_duplicates_and_unsorted_data() {
    let values = [0usize, 1, 2, 3, usize::MAX];
    for len in 0..=6 {
        for mut code in 0..values.len().pow(len) {
            let xs: Vec<_> = (0..len).map(|_| {
                let v = values[code % values.len()];
                code /= values.len();
                v
            }).collect();
            let sorted = xs.windows(2).all(|w| w[0] <= w[1]);
            let strict = xs.windows(2).all(|w| w[0] < w[1]);
            for value in [0, 1, 2, 3, 4, usize::MAX-1, usize::MAX] {
                let i = upper_bound(&xs, value);
                assert!(i <= xs.len());
                assert!(i == 0 || xs[i-1] <= value);
                assert!(i == xs.len() || xs[i] > value);
                if sorted {
                    assert_eq!(i, xs.iter().take_while(|&&k| k <= value).count());
                }
                let valid = xs.first() == Some(&0) && strict && xs.iter().all(|&k| k < value);
                assert_eq!(ordered(&xs, value), valid, "{xs:?}, limit={value}");
            }
        }
    }
}

#[test]
fn audio_endpoints_seek_to_the_next_chunk() {
    // Explicit byte ranges model unequal, whole stereo PCM chunks.
    let mut ends = Vec::new();
    let mut pos = 0;
    let mut expected = Vec::new();
    for (i, n) in [1, 147, 960, 1024, 31, 2, 1152].iter().enumerate() {
        pos += n*4;
        ends.push(pos);
        expected.resize(pos, i);
    }
    for (i, &chunk) in expected.iter().enumerate() {
        assert_eq!(upper_bound(&ends, i), chunk);
    }
    assert_eq!(upper_bound(&ends, pos), ends.len());
    assert_eq!(upper_bound(&ends, usize::MAX), ends.len());
}

#[test]
fn sync_key_predecessor_at_the_index_limit() {
    let mut xs: Vec<usize> = (0..500000).collect();
    assert!(ordered(&xs, xs.len()));
    for frame in 0..xs.len() {
        assert_eq!(upper_bound(&xs, frame), frame+1);
    }
    xs[499999] = 499998;
    assert!(!ordered(&xs, xs.len()));
    assert_eq!(upper_bound(&xs, 499998), xs.len());
    let sparse = [0, 6, 19, 21, 74, usize::MAX-1];
    assert!(ordered(&sparse, usize::MAX));
    for frame in (0..=1024).chain([usize::MAX-2, usize::MAX-1, usize::MAX]) {
        let key = sparse[upper_bound(&sparse, frame)-1];
        assert_eq!(Some(key), sparse.iter().copied().filter(|k| *k <= frame).max());
    }
}
