//! Display aspect is returned unreduced. The container describes the
//! visible image; only sample aspect is multiplied by the cropped size.
use display_ratio::resolve;

#[test]
fn all_sar_codes_and_escape_limits() {
    let table = [
        (1,1), (1,1), (12,11), (10,11), (16,11), (40,33), (24,11), (20,11),
        (32,11), (80,33), (18,11), (15,11), (64,33), (160,99), (4,3), (3,2), (2,1),
    ];
    let edges = [0, 1, 3, 255, 65534, 65535, 65536, usize::MAX];
    for id in (0..=256).chain([65535, usize::MAX]) {
        for x in edges {
            for y in edges {
                let ratio = if id == 255 && (1..=65535).contains(&x) && (1..=65535).contains(&y) {
                    (x, y)
                } else {
                    table.get(id).copied().unwrap_or((1, 1))
                };
                assert_eq!(resolve(723, 584, [1, 3, 2, 5], None, id, x, y),
                           Some((720*ratio.0, 576*ratio.1)));
                assert_eq!(resolve(723, 584, [1, 3, 2, 5], Some((1280, 720)), id, x, y),
                           Some((1280, 720)));
            }
        }
    }
    assert_eq!(resolve(4096, 2160, [0; 4], None, 255, 65535, 65535),
               Some((4096 * 65535, 2160 * 65535)));
}

#[test]
fn display_limits_and_invalid_container_never_fall_back() {
    let a = 4096 * u32::MAX as usize;
    let b = 2160 * u32::MAX as usize;
    for x in [0, 1, 2, a-1, a, a+1, usize::MAX] {
        for y in [0, 1, 2, b-1, b, b+1, usize::MAX] {
            let expected = ((1..=a).contains(&x) && (1..=b).contains(&y)).then_some((x, y));
            assert_eq!(resolve(1, 1, [0; 4], Some((x, y)), 255, 8, 9), expected);
        }
    }
}

#[test]
fn crop_edges_and_dimension_limits() {
    let offsets = [0, 1, 2, 3, 15, 16, 17, 2159, 2160, 4095, 4096, usize::MAX];
    for (w, h) in [(0, 1), (1, 0), (1, 1), (16, 17), (17, 16), (4096, 2160),
                   (4097, 2160), (4096, 2161), (usize::MAX, usize::MAX)] {
        for l in offsets {
            for t in offsets {
                for r in offsets {
                    for b in offsets {
                        let crop = [l, t, r, b];
                        // Wider arithmetic is independent of the ordered guards in resolve().
                        let cw = w as i128 - l as i128 - r as i128;
                        let ch = h as i128 - t as i128 - b as i128;
                        let ok = w <= 4096 && h <= 2160 && cw > 0 && ch > 0;
                        let expected = ok.then(|| (cw as usize * 12, ch as usize * 11));
                        assert_eq!(resolve(w, h, crop, None, 2, 7, 9), expected);
                        assert_eq!(resolve(w, h, crop, Some((16,9)), 255, 0, 0),
                                   ok.then_some((16,9)));
                    }
                }
            }
        }
    }
}
