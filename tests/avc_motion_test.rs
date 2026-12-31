use super::compensate;

// Direct per-pixel reference. Independently clamp every integer tap and
// evaluate the diagonal as a 6x6 dot product before the single rounding.
fn reference(src: &[u8], stride: usize, x: i32, y: i32, chroma: bool) -> u8 {
    let shift = if chroma { 3 } else { 2 };
    let (sx, fx) = (x.div_euclid(1<<shift), x.rem_euclid(1<<shift));
    let (sy, fy) = (y.div_euclid(1<<shift), y.rem_euclid(1<<shift));
    let at = |dx: i32, dy: i32| {
        let ix = (sx+dx).clamp(0, stride as i32-1);
        let iy = (sy+dy).clamp(0, (src.len()/stride) as i32-1);
        src[iy as usize*stride+ix as usize] as i32
    };
    if chroma {
        return (((8-fy)*((8-fx)*at(0,0)+fx*at(1,0))+
                 fy*((8-fx)*at(0,1)+fx*at(1,1))+32)/64) as u8;
    }
    let kernel = [1,-5,20,20,-5,1];
    let half = |hx: i32, hy: i32| {
        let mut sum = 0;
        for i in 0..6 {
            for j in 0..6 {
                let weight = |k: usize, h: i32| if h == 1 { kernel[k] }
                    else if k == 2+(h/2) as usize { 32 } else { 0 };
                let factor = weight(i,hx)*weight(j,hy);
                if factor != 0 { sum += factor*at(i as i32-2,j as i32-2); }
            }
        }
        ((sum+512)>>10).clamp(0,255)
    };
    let (a,b) = if fx%2 == 1 && fy%2 == 1 {
        (half(1,fy/2*2),half(fx/2*2,1))
    } else { (half(fx/2,fy/2),half((fx+1)/2,(fy+1)/2)) };
    ((a+b+1)/2) as u8
}

#[test]
fn motion_phases_and_borders() {
    let stride = 41;
    let rows = 37;
    let base = 23;
    let src: Vec<_> = (0..base+stride*rows).map(|i| ((i*71+i*i/13)^i) as u8).collect();
    for chroma in [false, true] {
        let unit = if chroma { 8 } else { 4 };
        let sizes = if chroma { [(2,4),(4,2),(8,8)] } else { [(4,8),(8,4),(16,16)] };
        for (w,h) in sizes {
            for (x,y,dx,dy) in [(0,0,-3,-1),(12,11,-1,2),(stride-w,rows-h,1,3),
                                (0,rows-h,-100,100),(stride-w,0,100,-100)] {
                for fx in 0..unit {
                    for fy in 0..unit {
                        let mv = (dx*unit+fx,dy*unit+fy);
                        let mut out = [99;256];
                        compensate(&src,&mut out,base,stride,rows,x,y,w,h,mv,chroma);
                        for j in 0..h {
                            for i in 0..w {
                                let expected = reference(&src[base..],stride,(x+i) as i32*unit+mv.0,
                                                         (y+j) as i32*unit+mv.1,chroma);
                                assert_eq!(out[j*w+i],expected,"{x} {y} {w} {h} {mv:?} {i} {j}");
                            }
                        }
                        assert!(out[w*h..].iter().all(|&v| v == 99));
                    }
                }
            }
        }
    }
}
