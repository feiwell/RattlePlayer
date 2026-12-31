use crate::frame_cache::{FrameCache, Reservation};

#[test]
fn two_slots_suffice_for_main10_b_pyramid() {
    // Display-to-decode permutation of build/ten-more/uhd.mp4. The
    // application may present the current picture without retaining it.
    let order = [0, 3, 4, 2, 5, 1, 8, 9, 7, 10, 6, 11];
    let mut pts = [0; 12];
    for (i, &index) in order.iter().enumerate() {
        pts[index] = i * 1000;
    }
    let (bytes, slots) = frame_layout::layout(3840, 2160, 7, true).unwrap();
    assert_eq!((bytes, slots), (24_883_200, 2));
    let mut cache = FrameCache::new(slots);
    let mut next = 0;
    for target in order {
        if let Some(frame) = cache.get(target) {
            assert_eq!(frame, [target as u8]);
        } else {
            assert!(next <= target, "picture {target} would need a GOP restart");
            while next <= target {
                cache.keep(next, pts[next], pts[target], vec![next as u8]);
                next += 1;
            }
        }
        assert!((0..12).filter(|&i| cache.get(i).is_some()).count() <= slots);
    }
    assert_eq!(next, 12);
}

#[test]
fn nearest_future_wins_and_a_seek_can_reuse_both_slots() {
    let mut cache = FrameCache::new(2);
    for (index, pts) in [(9, 900), (2, 200), (4, 400), (7, 700), (1, 100)] {
        cache.keep(index, pts, 100, vec![index as u8]);
    }
    assert_eq!(cache.get(2), Some(&[2][..]));
    assert_eq!(cache.get(4), Some(&[4][..]));
    for i in [9, 7, 1] { assert_eq!(cache.get(i), None); }
    for i in [8, 8, 6, 5] { cache.keep(i, i*100, 800, vec![i as u8]); }
    assert_eq!(cache.get(8), Some(&[8][..]));
    assert_eq!(cache.get(6), Some(&[6][..]));
    for i in [3, 1, 0] { cache.keep(i, i*100, 0, vec![i as u8]); }
    assert_eq!(cache.get(3), Some(&[3][..]));
    assert_eq!(cache.get(1), Some(&[1][..]));
}

#[test]
fn only_recycles_unretained_pixels() {
    let mut cache = FrameCache::new(1);
    assert!(cache.keep(3,300,200,vec![3;16]).is_empty());
    for (idx,pts) in [(1,100),(5,500),(3,300)] {
        let mut spare = cache.keep(idx,pts,200,vec![9;16]);
        assert_eq!(spare,vec![9;16]);
        spare.fill(0);
        assert_eq!(cache.get(3),Some(&[3;16][..]));
    }
    assert_eq!(cache.keep(2,200,0,vec![2;16]),vec![3;16]);
    assert!(cache.get(3).is_none());
    assert_eq!(cache.get(2),Some(&[2;16][..]));
}

#[test]
fn pipelined_reply_never_recycles_a_future_picture() {
    let mut cache = FrameCache::new(2);
    assert_eq!(cache.reserve_future(0), Some(Vec::new()));
    for i in [3, 1] { cache.keep(i,i*100,0,vec![i as u8; 8]); }
    assert_eq!(cache.reserve_future(0), None);
    assert_eq!(cache.take(4), None);
    let mut reply = cache.take(1).unwrap();
    assert_eq!(cache.take(1), None);
    assert_eq!(cache.reserve_future(100), Some(Vec::new()));
    cache.keep(4,400,100,vec![4; 8]);
    assert_eq!(cache.reserve_future(100), None);
    reply.fill(5);
    assert_eq!(cache.reserve_future(300), Some(vec![3; 8]));
    assert_eq!(cache.get(4), Some(&[4; 8][..]));
    assert_eq!(FrameCache::new(0).reserve_future(0), None);
}

#[test]
fn pipeline_only_promotes_the_immediate_successor() {
    let mut cache = FrameCache::new(2);
    for i in [5,3] { cache.keep(i,i,0,vec![i as u8]); }
    // 5 and 3 must survive while the next coded pictures are 1 and 2.
    assert!(matches!(cache.reserve(0,1,1),Some(Reservation::Direct)));
    assert!(matches!(cache.reserve(1,2,2),Some(Reservation::Direct)));
    assert!(cache.reserve(1,4,2).is_none());
    assert_eq!(cache.get(3),Some(&[3][..]));
    let Some(Reservation::Successor(frame)) = cache.reserve(2,4,3) else { panic!() };
    assert_eq!(frame,vec![3]);
    assert!(cache.get(3).is_none());
    assert!(cache.keep(4,4,2,vec![4]).is_empty());
    assert_eq!(cache.get(4),Some(&[4][..]));
    assert_eq!(cache.get(5),Some(&[5][..]));
    assert!(matches!(cache.reserve(5,7,6),Some(Reservation::Slot(_))));
}

#[test]
fn one_slot_and_no_reordering() {
    let mut cache = FrameCache::new(1);
    for i in 0..100 {
        cache.keep(i, i, i, vec![i as u8]);
        assert_eq!(cache.get(i), Some(&[i as u8][..]));
        if i != 0 { assert_eq!(cache.get(i-1), None); }
    }
    cache.clear();
    assert_eq!(cache.get(99), None);
    cache.keep(0, 0, 0, vec![0]);
    assert_eq!(cache.get(0), Some(&[0][..]));
}
