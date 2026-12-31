use super::{edge, line, ALPHA, BETA, TC};

// Walk each sample independently with the scalar filter. Comparing the whole
// plane also checks disabled lanes, untouched taps and neighboring rows.
#[test]
fn edges_match_scalar_lines() {
    let mut seed = 0x8419_7a31u32;
    let mut next = || {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        (seed >> 16) as usize
    };
    for uv in [false,true] {
        let width = if uv { 8 } else { 16 };
        for vertical in [false,true] {
            for qp in 0..=51 {
                for (alpha,beta) in [(0,0),(-12,12),(12,-12),(-6,-6),(6,6)] {
                    for bs in [[0;4],[1;4],[2;4],[3;4],[4;4],[0,1,2,3],[3,0,2,1]] {
                        let stride = width*(1+next()%2);
                        let (d,along) = if vertical { (1,stride) } else { (stride,1) };
                        let start = d*4*(1+next()%(width/4-1));
                        let mut got = vec![0x5a; stride*width];
                        for i in 0..width {
                            // Mix smooth and sharp lines, with both saturation limits.
                            let center = [0,1,127,254,255,next()%256][next()%6] as i32;
                            let spread = [1,2,5,9,17,255][next()%6];
                            for k in 0..8 {
                                let delta = (next()%(2*spread+1)) as i32-spread as i32;
                                got[start-4*d+i*along+k*d] = (center+delta).clamp(0,255) as u8;
                            }
                        }
                        let mut want = got.clone();
                        let ia = (qp as i32+alpha).min(51);
                        let ib = (qp as i32+beta).min(51);
                        if ia >= 16 && ib >= 16 {
                            let a = (ia-16) as usize;
                            let b = BETA[(ib-16) as usize];
                            for i in 0..width {
                                let s = bs[i*4/width];
                                if s == 0 { continue; }
                                let tc = if s == 4 { 0 } else { TC[a][s-1] };
                                line(&mut want,start+i*along,d,ALPHA[a],b,tc,s==4,uv);
                            }
                        }
                        edge(&mut got,start,stride,vertical,uv,qp,alpha,beta,&bs);
                        assert_eq!(got,want,"uv={uv} vertical={vertical} qp={qp} alpha={alpha} beta={beta} bs={bs:?}");
                    }
                }
            }
        }
    }
}
