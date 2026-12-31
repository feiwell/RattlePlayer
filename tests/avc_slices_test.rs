use super::*;

// P-skip references an IDR with distinct data in each row and plane.
// Construct the CAVLC bitstream here so the parallel path is exercised
// even on hosts without a video encoder.
fn ue(v: usize) -> String {
    let word = format!("{:b}", v+1);
    "0".repeat(word.len()-1) + &word
}

fn skip(first: usize, count: usize, frame_num: usize) -> Slice {
    // first_mb, P, pps, frame_num, default refs, no reordering, qp_delta,
    // disabled filter, mb_skip_run, rbsp_stop_one_bit.
    let mut bits = format!("{}11{frame_num:04b}001010{}1", ue(first), ue(count));
    while bits.len()%8 != 0 { bits.push('0'); }
    let data = (0..bits.len()).step_by(8)
        .map(|i| u8::from_str_radix(&bits[i..i+8],2).unwrap()).collect();
    Slice { nal: 1, data, first }
}

#[test]
fn slice_rows_preserve_reference_coordinates_and_reject_inconsistent_headers() {
    let p = Params {
        prefix: ([None;4], (0,0,0)), cols: 80, rows: 45, x: 0, y: 0,
        frame_bits: 4, poc_bits: 0, pps_id: 0, bottom_poc: false, filter_control: true,
        initial_qp: 26, chroma_offset: 0, max_refs: 1, l0: 1, l1: 1,
        weighted: false, bipred: 0, cabac: false, direct8: true, transform8: false, high: false,
    };
    let mut dpb = Dpb::new();
    let idr = dpb.header(&mut Bits::new(&[0]),2,true,true,0,4,0,false,1,1,1,false,0).unwrap();
    let pixels = (0..p.cols*p.rows*384).map(|i| ((i ^ (i>>8))%251) as u8).collect();
    dpb.store(idr, pixels, Motion::new(p.cols,p.rows,0,p.rows)).unwrap();
    for breaks in [vec![0, 3600], vec![0, 80, 3600], vec![0, 560, 1840, 2720, 3600],
                   vec![0, 79, 1326, 3600], vec![0, 80, 160, 2480, 3200, 3600]] {
        let mut units: Vec<_> = breaks.windows(2).map(|w| skip(w[0],w[1]-w[0],1)).collect();
        let mut frame = picture(&p,&units,&dpb).unwrap();
        frame.deblock(&p).unwrap();
        assert_eq!(frame.pixels, dpb.refs[0].pixels);
        assert_eq!(frame.filters.len(), units.len());
        for cell in 0..p.cols*p.rows*16 {
            assert_eq!(frame.motion.edge_motion(cell,0), (dpb.refs[0].id,0,0));
        }
        let last = units.len()-1;
        units[last].data.pop();
        assert!(picture(&p,&units,&dpb).is_none());
        if last > 0 {
            units[last] = skip(breaks[last],3600-breaks[last],2);
            assert!(picture(&p,&units,&dpb).is_none());
        }
    }
}

// Independent worker plans must produce precisely the same pixels as
// direct, full-frame filtering. One-row bands exercise the deferred join.
// Forced 4x4 checks also serve as an oracle for 8x8/16x16 motion groups.
#[test]
fn parallel_deblock_matches_direct_at_each_slice_boundary() {
    let p = Params {
        prefix: ([None;4], (0,0,0)), cols: 7, rows: 13, x: 0, y: 0,
        frame_bits: 4, poc_bits: 0, pps_id: 0, bottom_poc: false, filter_control: true,
        initial_qp: 26, chroma_offset: 0, max_refs: 1, l0: 1, l1: 1,
        weighted: false, bipred: 0, cabac: false, direct8: true, transform8: true, high: true,
    };
    let mut dpb = Dpb::new();
    let idr = dpb.header(&mut Bits::new(&[0]),2,true,true,0,4,0,false,1,1,1,false,0).unwrap();
    dpb.store(idr, vec![124; p.cols*p.rows*384], Motion::new(p.cols,p.rows,0,p.rows)).unwrap();
    for mode in 0..3 {
        let mut picture = Frame::new(&p,0,p.rows);
        for (j,(start,end)) in [(0,1),(1,6),(6,7),(7,13)].into_iter().enumerate() {
            let mut band = Frame::new(&p,start*p.cols,end-start);
            let h = dpb.header(&mut Bits::new(&[0]),0,false,false,1,4,0,false,1,1,1,false,0).unwrap();
            band.motion.start_slice(0,&dpb,&h).unwrap();
            band.filters.push(SliceFilter { first: start*p.cols, end: end*p.cols, mode: (mode+j)%3,
                                            alpha: 8-4*j as i32, beta: 2*j as i32-2 });
            for k in 0..p.cols*band.rows {
                let n = k+band.origin;
                band.qps.push((34+n%17,32+n%12));
                let intra = n%11 == 0;
                band.intra.push(intra);
                if intra { band.edges.push(Edges::All); continue; }
                let small = n%3 != 0;
                let mut bits = if small { "1111".to_owned() } else { String::new() };
                for i in 0..if small {4} else {1} {
                    bits += &ue(((n*7+i*11)%13)*2);
                    bits += &ue(((n*5+i*3)%7)*2);
                }
                while bits.len()%8 != 0 { bits.push('0'); }
                let data: Vec<u8> = (0..bits.len()).step_by(8)
                    .map(|i| u8::from_str_radix(&bits[i..i+8],2).unwrap()).collect();
                band.motion.predict(&mut Bits::new(&data), &mut None, k, if small {3} else {0},
                                    &dpb,&h,&mut band.pixels).unwrap();
                if n%5 == 0 {
                    band.edges.push(Edges::Transform8);
                    let pos = ((k/p.cols)*4+1)*p.cols*4 + (k%p.cols)*4;
                    band.context.counts[pos] = 1;
                } else {
                    band.edges.push(if small { Edges::NoLuma8 } else { Edges::NoLuma16 });
                }
            }
            band.header = Some(h);
            for (i,v) in band.pixels.iter_mut().enumerate() {
                *v = (121 + ((i*7+i/13+j)%13)) as u8;
            }
            band.prepare_filter(&p).unwrap();
            if j == 0 {
                picture.idr_id = band.idr_id;
                picture.header = Some(dpb.header(&mut Bits::new(&[0]),0,false,false,1,4,0,false,1,1,1,false,0).unwrap());
            }
            picture.append(band).unwrap();
        }
        let before = picture.pixels.clone();
        picture.deblock(&p).unwrap();
        let planned = std::mem::replace(&mut picture.pixels,before);
        assert_ne!(planned, picture.pixels);
        picture.plans.clear();
        for e in &mut picture.edges {
            if matches!(e, Edges::NoLuma8 | Edges::NoLuma16) { *e = Edges::All; }
        }
        picture.deblock(&p).unwrap();
        let diff = planned.iter().zip(&picture.pixels).position(|(a,b)|a!=b);
        assert_eq!(diff, None, "mode={mode}");
    }
}

#[test]
fn slice_motion_rebinds_and_rejects_invalid_reference_layouts() {
    let mut dpb = Dpb::new();
    let idr = dpb.header(&mut Bits::new(&[0]),2,true,true,0,4,0,false,1,1,1,false,0).unwrap();
    dpb.store(idr, vec![42; 3*4*384], Motion::new(3,4,0,4)).unwrap();
    let mut h = dpb.header(&mut Bits::new(&[0]),0,false,false,1,4,0,false,1,1,1,false,0).unwrap();
    let mut motion = Motion::new(3,2,1,4);
    motion.start_slice(0,&dpb,&h).unwrap();
    h.lists[0][0] = 1;
    assert!(motion.start_slice(3,&dpb,&h).is_none());
    h.lists[0] = vec![0; 33];
    assert!(motion.start_slice(3,&dpb,&h).is_none());
    h.lists[0] = vec![0];
    dpb.refs[0].pixels.pop();
    assert!(motion.start_slice(3,&dpb,&h).is_none());
}
