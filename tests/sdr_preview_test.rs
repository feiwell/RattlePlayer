use super::*;

#[test]
fn reject_hdr_and_wide_sdr() {
    for tags in [[2,1,1,1], [0,9,1,9], [1,2,16,9], [0,1,18,1]] {
        assert!(Matrix::new(tags).is_none());
    }
}

#[test]
fn rows_match_numeric_reference_at_each_range_and_width() {
    // Two full luma lines are paired with only one U and V line. Include
    // padding sentinels to catch stores beyond each component or row.
    for width in [2usize,14,16,18,30,32,34,1306,4096] {
        let words: Vec<_> = (0..width*3)
            .map(|i| ((i*193+i*i/7+width*79) & 1023) as u16).collect();
        let raw: Vec<_> = words.iter().flat_map(|x| x.to_le_bytes()).collect();
        let mut dst = vec![117;6*width+8];
        for full in [0,1] {
            for code in [1,2,5,6,9,255] {
                let m = Matrix::new([full,1,1,code]).unwrap();
                let (kr,kb) = match code {
                    1 => (0.2126f64,0.0722f64),
                    9 => (0.2627,0.0593),
                    _ => (0.299,0.114)
                };
                let kg = 1.0-kr-kb;
                let (black,ys,cs) = if full==1 { (0f32,1023f64,1023f64) } else { (64.,876.,896.) };
                m.rows(&mut dst,&raw[..4*width],&raw[4*width..5*width],&raw[5*width..],width);
                for x in 0..2*width {
                    let y = (words[x] as f32-black)*(1.0/ys) as f32;
                    let u = words[2*width+x%width/2] as f32-512.;
                    let v = words[5*width/2+x%width/2] as f32-512.;
                    let red = v*(2.0*(1.0-kr)/cs) as f32;
                    let blue = u*(2.0*(1.0-kb)/cs) as f32;
                    let green = blue*(-kb/kg) as f32+red*(-kr/kg) as f32;
                    for (plane,diff) in [red,green,blue].into_iter().enumerate() {
                        let want = ((y+diff).clamp(0.,1.)*255.+0.5) as u8;
                        assert_eq!(dst[(x/width*3+plane)*width+x%width],want);
                    }
                }
                assert_eq!(&dst[6*width..], &[117;8]);
            }
        }
    }
}

#[cfg(feature = "simd")]
#[test]
fn vector_quantization_matches_saturating_cast_at_half_steps() {
    for n in 0..=255 {
        let x = (n as f32+0.5)/255.;
        let v = [-2., -0., 0., f32::from_bits(x.to_bits()-1), x,
                 f32::from_bits(x.to_bits()+1), 1., 2.];
        let expected = v.map(|a| (a*255.+0.5) as u8);
        let bytes = pair(f32x8::from_array(v),f32x8::from_array(v)).to_array();
        assert_eq!(bytes[..8],expected);
        assert_eq!(bytes[8..],expected);
    }
}
