use super::*;

#[test]
fn butterflies_match_direct_matrix() {
    let mut seed = 719u32;
    for n in [4, 8, 16, 32] {
        for case in 0..n+40 {
            let mut v = [0; 32];
            for k in 0..n {
                seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                v[k] = if case >= n { seed as i16 as i32 }
                    else if case == k { -32768 } else { 0 };
            }
            let out = inverse(&v, n, false);
            for x in 0..n {
                let mut sum = 64*v[0];
                for k in 1..n {
                    let phase = (2*x+1)*k*(32/n);
                    let term = COSINE[phase % 64]*v[k];
                    sum += if phase & 64 == 0 { term } else { -term };
                }
                assert_eq!(out[x], sum, "size {n} column {x} case {case}");
            }
        }
    }
}

#[test]
fn dc_shortcut_matches_two_transforms() {
    for depth in [8, 10] {
        for log in [2, 3, 4, 5] {
            for level in [-32768, -222, -1, 1, 222, 32767] {
                for qp in [0, 5, 6, 31, 51+6*(depth-8)] {
                    let mut coeff = [0;1024];
                    coeff[0] = level;
                    let mut expected: Vec<_> = (0..41*39).map(|i| ((i*71)%(1<<depth)) as u16).collect();
                    let mut pixels = expected.clone();
                    add(&mut expected,41,7,2,log,qp,false,false,&coeff,false,depth).unwrap();
                    add(&mut pixels,41,7,2,log,qp,false,false,&coeff,true,depth).unwrap();
                    assert_eq!(pixels, expected);
                }
            }
        }
    }
}
