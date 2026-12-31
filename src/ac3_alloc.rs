// AC-3 integer psychoacoustic model, ITU-R BS.1196-1 §7.2. See docs/AC3-TABLES.md.
// The exponent, masking and mantissa scales here are fixed by the bitstream.
// One differing pointer would move the bit cursor for all remaining channels.

// Band starts and an exclusive sentinel. A coupling channel may begin in
// the middle of a wide band, so integration also clips the lower boundary.
const BANDS: [usize; 51] = [
    0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,
    28,31,34,37,40,43,46,49,55,61,67,73,79,85,97,109,121,133,157,181,205,229,253,
];

// Log-domain correction vs half the absolute difference; all entries from
// address 210 through 255 are zero.
const ADD: [u8; 210] = [
    64,63,62,61,60,59,58,57,56,55,54,53,52,52,51,50,
    49,48,47,47,46,45,44,44,43,42,41,41,40,39,38,38,
    37,36,36,35,35,34,33,33,32,32,31,30,30,29,29,28,
    28,27,27,26,26,25,25,24,24,23,23,22,22,21,21,21,
    20,20,19,19,19,18,18,18,17,17,17,16,16,16,15,15,
    15,14,14,14,13,13,13,13,12,12,12,12,11,11,11,11,
    10,10,10,10,10,9,9,9,9,9,8,8,8,8,8,8,
    7,7,7,7,7,7,6,6,6,6,6,6,6,6,5,5,
    5,5,5,5,5,5,4,4,4,4,4,4,4,4,4,4,
    4,3,3,3,3,3,3,3,3,3,3,3,3,3,3,2,
    2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,2,
    2,2,1,1,1,1,1,1,1,1,1,1,1,1,1,1,
    1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,
    1,1,
];

// Absolute thresholds divided by 16, in the fscod order 48, 44.1, 32 kHz.
const THRESHOLD: [[u8; 50]; 3] = [
    [77,77,68,64,62,60,59,59,58,58,58,58,58,57,57,57,56,56,55,55,
     54,54,53,53,52,52,51,50,49,48,47,47,47,47,48,49,52,57,62,66,
     70,73,74,70,68,68,82,128,132,132],
    [79,79,70,65,62,61,60,59,59,58,58,58,58,58,57,57,57,56,56,56,
     55,55,54,54,53,53,52,52,50,49,48,47,47,47,47,48,50,53,57,62,
     66,69,74,73,70,68,72,99,132,132],
    [88,88,75,69,66,63,62,61,60,59,59,59,58,58,58,58,58,58,58,58,
     57,57,57,57,56,56,56,55,54,53,52,51,50,49,48,47,47,47,48,49,
     51,53,60,65,71,74,70,68,69,78],
];

const POINTER: [u8; 64] = [
    0,1,1,1,1,1,2,2,3,3,3,4,4,5,5,6,
    6,6,6,7,7,7,7,8,8,8,8,9,9,9,9,10,
    10,10,10,11,11,11,11,12,12,12,12,13,13,13,13,14,
    14,14,14,14,14,14,14,15,15,15,15,15,15,15,15,15,
];

fn energy(exponent: u8) -> i32 { 3072 - 128 * exponent as i32 }

// All side information is passed as raw codes. ba: slow/fast decay, slow
// gain, dB/bit, floor. snr: coarse, fine, fast gain. leak: fast, slow.
// Only write [start, end); these are absolute transform bin indices.
pub fn allocate(exp: &[u8], bap: &mut [u8], start: usize, end: usize, fscod: usize,
                ba: [usize; 5], snr: [usize; 3], leak: [usize; 2],
                delta: &[(usize, usize, usize)]) -> Option<()> {
    if end > 253 || start >= end || end > exp.len() || end > bap.len() || fscod >= 3
        || (start == 0 && end != 7 && end < 37) || (start != 0 && start < 37)
        || ba[0] > 3 || ba[1] > 3 || ba[2] > 3 || ba[3] > 3 || ba[4] > 7
        || snr[0] > 63 || snr[1] > 15 || snr[2] > 7 || leak[0] > 7 || leak[1] > 7
        || delta.len() > 8 || (end == 7 && !delta.is_empty()) { return None; }
    for &e in &exp[start..end] { if e > 24 { return None; } }
    let mut first = 0;
    while BANDS[first+1] <= start { first += 1; }
    let mut adjustments = [0i32; 50];
    let mut cursor = first;
    for &(offset, length, code) in delta {
        if offset > 31 || length > 15 || code > 7 { return None; }
        cursor += offset;
        if cursor >= 50 || length > 50-cursor { return None; }
        let step = code as i32 - if code < 4 { 4 } else { 3 };
        for x in &mut adjustments[cursor..cursor+length] { *x = step * 128; }
        cursor += length;
    }
    if snr[0] == 0 && snr[1] == 0 {
        for v in &mut bap[start..end] { *v = 0; }
        return Some(());
    }

    // Sum one band at a time. The log correction is rounded after each bin,
    // so a tree reduction or a single floating-point log would not be exact.
    let mut power = [0i32; 50];
    let mut stop = first;
    while BANDS[stop] < end {
        let bin = BANDS[stop].max(start);
        let mut sum = energy(exp[bin]);
        for &e in &exp[bin+1..end.min(BANDS[stop+1])] {
            let p = energy(e);
            let i = ((sum-p).abs()/2) as usize;
            sum = sum.max(p);
            if i < ADD.len() { sum += ADD[i] as i32; }
        }
        power[stop] = sum;
        stop += 1;
    }

    let slow_decay = 15 + 2*ba[0] as i32;
    let fast_decay = 63 + 20*ba[1] as i32;
    let slow_gain = [1344,1240,1144,1040][ba[2]];
    let knee = [0,1792,2304,2816][ba[3]];
    let floor = [752,688,624,560,496,368,240,-2048][ba[4]];
    let offset = ((snr[0] as i32-15)*16 + snr[1] as i32)*4;
    let fast_gain = (snr[2] as i32+1)*128;
    let mut fast = 768 + 256*leak[0] as i32;
    let mut slow = 768 + 256*leak[1] as i32;
    let mut low = 0;
    // Low-frequency initialization uses the fast branch alone until the
    // first non-decreasing pair at bands 2..6. LFE has no eighth band.
    let mut initial = first == 0;
    for band in first..stop {
        let p = power[band];
        if band >= 20 {
            low = (low-128).max(0);
        } else if band+1 < stop {
            if power[band+1] == p+256 { low = if band < 7 { 384 } else { 320 }; }
            else if p > power[band+1] { low = (low-64).max(0); }
        }
        let excitation = if initial {
            fast = p - fast_gain;
            slow = p - slow_gain;
            if band == 6 || (band >= 2 && p <= power[band+1]) { initial = false; }
            fast-low
        } else {
            fast = (fast-fast_decay).max(p-fast_gain);
            slow = (slow-slow_decay).max(p-slow_gain);
            (fast-low).max(slow)
        };
        let threshold = 16*THRESHOLD[fscod][band] as i32;
        let curve = (excitation + (knee-p).max(0)/4).max(threshold) + adjustments[band];
        let mask = ((curve-offset-floor).max(0) & 0x1fe0) + floor;
        for k in start.max(BANDS[band])..end.min(BANDS[band+1]) {
            let address = ((energy(exp[k])-mask) >> 5).max(0).min(63);
            bap[k] = POINTER[address as usize];
        }
    }
    Some(())
}
