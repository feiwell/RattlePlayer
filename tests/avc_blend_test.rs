use super::*;

#[test]
fn weighted_motion_matches_per_pixel_blend_with_different_strides() {
    let mut h = Dpb::new().header(&mut Bits::new(&[0]),2,true,true,0,4,0,false,1,1,1,false,0).unwrap();
    let a: Vec<_> = (0..1024).map(|i| (i*31+27) as u8).collect();
    let b: Vec<_> = (0..1024).map(|i| (i*63+9) as u8).collect();
    for (w,height) in [(2,4),(4,8),(8,4),(8,8),(16,16)] {
        for (sa,sb) in [(w,w),(19,w),(w,23),(29,35)] {
            let views = [(&a[..],sa),(&b[..],sb)];
            for (r0,r1) in [(3,-1),(-1,2),(3,2)] {
                for mode in 0..3 {
                    h.explicit = mode==1;
                    h.implicit = mode==2;
                    for shift in [0,1,2,5,7] {
                        h.denom = [shift;3];
                        for &(wa,wb,u,v) in &[(-128,127,-127,126),(127,-1,127,127),
                            (1<<shift,1<<shift,0,0),(0,1<<shift,0,-1),(0,0,1,1)] {
                            h.weights[0][3][0] = (wa,u);
                            h.weights[1][2][0] = (wb,v);
                            for blend in [-64,0,32,64,128] {
                                h.blend[3][2] = blend;
                                let mut dst = [99;512];
                                h.combine(0,r0,r1,&views,&mut dst,3,31,w,height);
                                let mut expected = [99;512];
                                for j in 0..height {
                                    for i in 0..w {
                                        let x = a[j*sa+i] as i32;
                                        let y = b[j*sb+i] as i32;
                                        let value = if r0<0 || r1<0 {
                                            let (s,gain,off) = if r0<0 {(y,wb,v)} else {(x,wa,u)};
                                            if h.explicit {
                                                ((gain*s+((1<<shift)/2))>>shift)+off
                                            } else { s }
                                        } else if h.explicit {
                                            ((wa*x+wb*y+(1<<shift))>>(shift+1))+((u+v+1)>>1)
                                        } else if h.implicit {
                                            ((64-blend)*x+blend*y+32)>>6
                                        } else { (x+y+1)>>1 };
                                        expected[j*31+3+i] = value.clamp(0,255) as u8;
                                    }
                                }
                                assert_eq!(dst,expected);
                            }
                        }
                    }
                }
            }
        }
    }
}
