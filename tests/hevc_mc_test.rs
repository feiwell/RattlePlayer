use super::*;

// Deliberately direct implementation without scanline reuse, vector loads
// or integer shortcuts. Preserve the normative truncation between passes.
fn sample(src: &[u16], stride: usize, x: usize, y: usize, mv: Prediction,
          chroma: bool, depth: usize) -> i32 {
    let unit = if chroma { 8 } else { 4 };
    let taps = if chroma { 4 } else { 8 };
    let phase = |m: i32| {
        let i = m.rem_euclid(unit) as usize;
        if chroma { CHROMA[i] } else { LUMA[i] }
    };
    let left = x as i32 + mv.1.div_euclid(unit) + 1 - taps/2;
    let top = y as i32 + mv.2.div_euclid(unit) + 1 - taps/2;
    let fx = phase(mv.1);
    let fy = phase(mv.2);
    let mut sum = 0;
    for j in 0..taps {
        let row = (top+j).clamp(0, (src.len()/stride) as i32-1) as usize;
        let mut h = 0;
        for i in 0..taps {
            let col = (left+i).clamp(0, stride as i32-1) as usize;
            h += fx[i as usize]*src[row*stride+col] as i32;
        }
        sum += (h >> (depth-8))*fy[j as usize];
    }
    sum >> 6
}

#[test]
fn every_phase_weight_tail_and_clamped_border() {
    let (width, height) = (96, 24);
    for depth in [8,10] {
        let max = (1<<depth)-1;
        let src: Vec<_> = (0..width*height).map(|i| ((i*1117+i*i/7) & max) as u16).collect();
        let other: Vec<_> = src.iter().rev().copied().collect();
        let mut dst = vec![65535; src.len()];
        for chroma in [false,true] {
            let unit = if chroma { 8 } else { 4 };
            for fx in 0..unit {
                for fy in 0..unit {
                    let k = (fx*unit+fy) as usize;
                    let side = if chroma { 2 } else { 4 };
                    let w = side * [1,2,3,4,6,8,12,16][k%8];
                    for (x,y,dx,dy) in [(0,0,-3,-5),(8,8,0,0),(width-w,height-4,2,1)] {
                        for (bi,weights,denom) in [
                            (false, [(1,0),(1,0)], 0), (true, [(1,0),(1,0)], 0),
                            (false, [(145,-95),(0,0)], 7), (true, [(-5,75),(21,-9)], 3)
                        ] {
                            let a = (0,dx*unit+fx,dy*unit+fy);
                            let b = (if bi {0} else {-1}, -a.1,-a.2);
                            let pu = (x,y,w,4);
                            dst.fill(65535);
                            plane(&mut dst,&src,&other,width,pu,[a,b],weights,denom,chroma,depth,0);
                            let shift = denom+14-depth;
                            for j in y..y+4 {
                                let row = &dst[j*width..(j+1)*width];
                                assert!(row[..x].iter().chain(&row[x+w..]).all(|&v| v==65535));
                                for i in x..x+w {
                                    let s0 = sample(&src,width,i,j,a,chroma,depth)*weights[0].0;
                                    let o0 = weights[0].1 << (depth-8);
                                    let expect = if bi {
                                        let s1 = sample(&other,width,i,j,b,chroma,depth)*weights[1].0;
                                        let o1 = weights[1].1 << (depth-8);
                                        (((s0+s1) >> shift)+o0+o1+1) >> 1
                                    } else { ((s0+(1<<(shift-1))) >> shift)+o0 };
                                    assert_eq!(row[i],expect.clamp(0,max as i32) as u16,
                                        "depth={depth} pu={pu:?} mv={a:?} weights={weights:?} ({i},{j})");
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
