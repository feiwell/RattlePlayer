use super::*;

// The reference reads all neighbors from the unmodified plane, including
// the first and last lines around independently signaled slice boundaries.
fn oracle(filter: &Filter, pixels: &[u16]) -> Vec<u16> {
    let mut out = pixels.to_vec();
    let mut base = 0;
    for plane in 0..3 {
        let div = if plane == 0 { 1 } else { 2 };
        let (w,h,n) = (filter.w/div,filter.h/div,filter.size/div);
        for (i, slice) in filter.slices.iter().enumerate() {
            let top = if slice.across {0} else {slice.top/div};
            let bottom = if filter.slices.get(i+1).is_some_and(|s| s.across) {h} else {slice.bottom/div};
            for y in slice.top/div..slice.bottom/div {
                for x in 0..w {
                    let (kind,dir,v) = filter.offsets[y/n*filter.cols+x/n][plane];
                    let pos = base+y*w+x;
                    let a = pixels[pos] as i32;
                    let delta = match kind {
                        1 => v.get(((a as usize >> (filter.depth-5))+32-dir)%32).copied().unwrap_or(0),
                        2 => {
                            let dx = (dir != 1) as usize;
                            let dy = (dir != 0) as usize;
                            if x<dx || x+dx>=w || y<top+dy || y+dy>=bottom { continue; }
                            let d = [1,w,w+1,w-1][dir];
                            let class = (a-pixels[pos-d] as i32).signum()+(a-pixels[pos+d] as i32).signum();
                            [v[0],v[1],0,v[2],v[3]][(class+2) as usize]
                        }
                        _ => 0,
                    };
                    out[pos] = (a+delta).clamp(0,(1<<filter.depth)-1) as u16;
                }
            }
        }
        base += w*h;
    }
    out
}

#[test]
fn deblocking_by_ctu_row_matches_full_passes() {
    let refs = crate::hevc_dpb::filter_refs();
    for depth in [8,10] {
        for log in [5,6] {
            let size = 1usize << log;
            for tail in [8,size-8,size] {
                let (w,h) = (size*3+8,size*4+tail);
                let mut f = Filter::new(w,h,log,depth);
                f.begin_slice(0,h,false,true,2,-2).unwrap();
                let mut motion = Motion::new(w,h,log);
                for y in (0..h).step_by(4) {
                    for x in (0..w).step_by(4) {
                        let k = (y/4)*(w/4)+x/4;
                        let intra = k%5 == 0;
                        f.mark(x,y,2,24+k%25+6*(depth-8),intra,k%3==1);
                        if !intra {
                            let idx = (k%2) as i32;
                            let dx = (k%17) as i32-8;
                            motion.field.put((x,y,4,4),[(idx,dx,3),(1-idx,0,-dx)]).unwrap();
                        }
                    }
                }
                let mut pixels = vec![0u16; w*h*3/2];
                for (i,v) in pixels.iter_mut().enumerate() {
                    *v = (100+((i/8+i/w)%7) as u16) << (depth-8);
                }
                let mut full = pixels.clone();
                f.finish_deblock(&mut full,&motion,-5,7,&refs,false).unwrap();
                assert_ne!(full,pixels);
                for y in (0..h).step_by(size).rev() {
                    f.deblock_row(&mut pixels,&motion,y,-5,7,&refs).unwrap();
                }
                f.finish_deblock(&mut pixels,&motion,-5,7,&refs,true).unwrap();
                let diff = pixels.iter().zip(&full).position(|(a,b)| a!=b);
                assert!(diff.is_none(),"depth={depth} size={size} tail={tail} diff={diff:?}");
            }
        }
    }
}

#[test]
fn sao_matches_full_planes_at_slice_and_ctu_boundaries() {
    for depth in [8,10] {
        for log in [4,5,6] {
            let n = 1usize << log;
            let (w,h) = (n*2+8,n*3+8);
            let pixels: Vec<_> = (0..w*h*3/2)
                .map(|i| ((i.wrapping_mul(3001)^(i*i/15)) & ((1<<depth)-1)) as u16).collect();
            for mask in 0..4 {
                let mut f = Filter::new(w,h,log,depth);
                f.begin_slice(0,n,false,false,0,0).unwrap();
                f.begin_slice(n,n*3,mask&1!=0,false,0,0).unwrap();
                f.begin_slice(n*3,h,mask&2!=0,false,0,0).unwrap();
                f.enabled = [true;3];
                let m = (1 << (depth-5))-1;
                for mode in 0..7 {
                    for (i, cell) in f.offsets.iter_mut().enumerate() {
                        for plane in 0..3 {
                            cell[plane] = match (i+plane+mode)%7 {
                                0 => OFF,
                                1 => (1,30,[m,-m,-m,m]),
                                2 => (1,0,[-m,m,3,-3]),
                                k => (2,k-3,[m,2,-3,-m]),
                            };
                        }
                    }
                    // Boundary between a disabled row and an enabled one
                    // still needs the original scanline for edge offsets.
                    if mode < 4 {
                        for cell in &mut f.offsets[mode*f.cols..(mode+1)*f.cols] {
                            for plane in [0,2] { cell[plane] = OFF; }
                        }
                    }
                    let mut dst = pixels.clone();
                    let (y,uv) = dst.split_at_mut(w*h);
                    let (cb,cr) = uv.split_at_mut(w*h/4);
                    for (plane,data) in [y,cb,cr].into_iter().enumerate() {
                        let div = if plane == 0 { 1 } else { 2 };
                        let first = (1+mode%3)*n/div;
                        let stride = w/div;
                        let (a,b) = data.split_at_mut(first*stride);
                        let edge = a[a.len()-stride..].to_vec();
                        f.sao_section(plane,0,a,&[],&b[..stride]);
                        f.sao_section(plane,first,b,&edge,&[]);
                    }
                    let expected = oracle(&f,&pixels);
                    let diff = dst.iter().zip(expected).position(|(&a,b)|a!=b);
                    assert!(diff.is_none(),"depth={depth} size={n} mask={mask} mode={mode} diff={diff:?}");
                }
            }
        }
    }
}
