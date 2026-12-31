// H.265 residual_coding(), Main / Main 10 4:2:0. Both use the signed 16-bit
// coefficient range (extended_precision_processing_flag is unsupported).
// Visit groups of 16 in reverse and write coefficients in natural raster order.
use crate::bits::Bits;
use crate::hevc_cabac::{Cabac, LAST_X, LAST_Y, SIG_GROUP, SIG, GREATER1, GREATER2};

// Scan index -> raster position. Diagonals run from bottom left to top right.
const DIAG4: [usize;16] = [0,4,1,8,5,2,12,9,6,3,13,10,7,14,11,15];
const DIAG8: [usize;64] = [
    0,8,1,16,9,2,24,17,10,3,32,25,18,11,4,40,33,26,19,12,5,
    48,41,34,27,20,13,6,56,49,42,35,28,21,14,7,57,50,43,36,
    29,22,15,58,51,44,37,30,23,59,52,45,38,31,60,53,46,39,
    61,54,47,62,55,63,
];

fn scan(i: usize, width: usize, direction: usize) -> usize {
    if direction == 1 { return i; }
    if direction == 2 { return i / width + i % width * width; }
    match width {
        8 => DIAG8[i],
        4 => DIAG4[i],
        2 => [0,2,1,3][i],
        _ => 0,
    }
}

// Invert the scan at the signalled final coefficient. Each diagonal begins
// on the left or bottom edge. Count the lower-right triangle by reflection.
fn scan_index(x: usize, y: usize, width: usize, direction: usize) -> usize {
    if direction == 1 { return y*width+x; }
    if direction == 2 { return x*width+y; }
    let sum = x+y;
    if sum < width { return sum*(sum+1)/2+x; }
    let tail = 2*width-2-sum;
    width*width-1-tail*(tail+1)/2-(width-1-x)
}

fn bypass(b: &mut Bits<'_>, c: &mut Cabac, count: usize) -> Option<usize> {
    let mut value = 0;
    for _ in 0..count { value = (value << 1) | c.bypass(b)?; }
    Some(value)
}

fn prefix(b: &mut Bits<'_>, c: &mut Cabac, base: usize, log2: usize, chroma: bool) -> Option<usize> {
    let (start, shift) = if chroma { (15, log2-2) }
        else { (3*(log2-2) + (log2-1)/4, (log2+1)/4) };
    let mut n = 0;
    while n < 2*log2-1 && c.bin(b, base+start+(n >> shift))? != 0 { n += 1; }
    Some(n)
}

fn coordinate(b: &mut Bits<'_>, c: &mut Cabac, p: usize) -> Option<usize> {
    if p < 4 { return Some(p); }
    let k = p/2-1;
    Some(((2 + p%2) << k) + bypass(b, c, k)?)
}

fn sig_context(log2: usize, chroma: bool, direction: usize, neighbors: usize,
               group: usize, pos: usize) -> usize {
    let base = SIG + if chroma { 27 } else { 0 };
    if group == 0 && pos == 0 { return base; }
    if log2 == 2 { return base + [0,1,4,5,2,3,4,5,6,6,8,8,7,7,8,8][pos]; }
    let offset = if log2 == 3 {
        if direction == 0 || chroma { 9 } else { 15 }
    } else if chroma { 12 } else { 21 };
    let x = pos % 4;
    let y = pos / 4;
    let count = match neighbors {
        0 => if x+y == 0 { 2 } else if x+y <= 2 { 1 } else { 0 },
        1 => 2-y.min(2),
        2 => 2-x.min(2),
        _ => 2,
    };
    base + offset + count + if group != 0 && !chroma { 3 } else { 0 }
}

fn remainder(b: &mut Bits<'_>, c: &mut Cabac, rice: usize) -> Option<usize> {
    let mut ones = 0usize;
    while c.bypass(b)? != 0 {
        ones += 1;
        // The extension alone would exceed the signed 16-bit level range.
        if ones+rice > 17 { return None; }
    }
    if ones < 3 { return Some((ones << rice) + bypass(b, c, rice)?); }
    let width = ones-3+rice;
    Some((2 << rice) + (1 << width) + bypass(b, c, width)?)
}

// Return whether any of the first eight coefficients exceeded one. This
// state changes the context set of the next nonempty group, unlike Rice.
fn levels(b: &mut Bits<'_>, c: &mut Cabac, set: usize, chroma: bool, hidden: bool,
          indices: &[usize], coeff: &mut [i32;1024]) -> Option<bool> {
    let count = indices.len();
    let mut abs = [1usize;16];
    let mut state = 1;
    let mut first = count;
    let base = GREATER1 + 4*set + if chroma { 16 } else { 0 };
    for i in 0..count.min(8) {
        if c.bin(b, base+state)? != 0 {
            abs[i] = 2;
            if first == count { first = i; }
            state = 0;
        } else if state != 0 { state = (state+1).min(3); }
    }
    if first < count {
        abs[first] += c.bin(b, GREATER2 + set + if chroma { 4 } else { 0 })?;
    }
    let mut negative = [false;16];
    for i in 0..count-hidden as usize { negative[i] = c.bypass(b)? != 0; }
    let mut rice = 0;
    let mut sum = 0;
    for i in 0..count {
        // Before the eighth flag limit only the first greater-than-one
        // coefficient gets a greater-than-two flag. All later levels escape.
        let threshold = if i >= 8 { 1 } else if i == first { 3 } else { 2 };
        if abs[i] == threshold {
            abs[i] += remainder(b, c, rice)?;
            if rice < 4 && abs[i] > 3 << rice { rice += 1; }
        }
        sum += abs[i];
        if hidden && i+1 == count { negative[i] = sum%2 != 0; }
        if abs[i] > 32767 + negative[i] as usize { return None; }
        coeff[indices[i]] = if negative[i] { -(abs[i] as i32) } else { abs[i] as i32 };
    }
    Some(state == 0)
}

// mode 35 denotes inter; otherwise mode is the resolved prediction mode of
// this plane. The caller supplies an already zeroed coefficient block and
// disables sign hiding for transquant bypass. Return true for DC only.
pub fn decode(b: &mut Bits<'_>, c: &mut Cabac, log2: usize, plane: usize,
              mode: usize, sign_hide: bool, coeff: &mut [i32;1024]) -> Option<bool> {
    if log2 < 2 || log2 > 5 || plane > 2 || mode > 35 { return None; }
    let width = 1usize << log2;
    let side = width/4;
    let chroma = plane != 0;
    let mut direction = 0;
    if log2 == 2 || (log2 == 3 && !chroma) {
        if mode >= 6 && mode <= 14 { direction = 2; }
        if mode >= 22 && mode <= 30 { direction = 1; }
    }
    // Both prefixes precede both suffixes. Vertical scans exchange axes.
    let px = prefix(b, c, LAST_X, log2, chroma)?;
    let py = prefix(b, c, LAST_Y, log2, chroma)?;
    let a = coordinate(b, c, px)?;
    let z = coordinate(b, c, py)?;
    let (x, y) = if direction == 2 { (z,a) } else { (a,z) };
    if x >= width || y >= width { return None; }
    let last = (y/4)*side + x/4;
    let last_pos = scan_index(x%4,y%4,4,direction);
    let mut coded = [false;64];
    let mut previous = false;
    let mut i = scan_index(x/4,y/4,side,direction)+1;
    while i > 0 {
        i -= 1;
        let group = scan(i, side, direction);
        let gx = group%side;
        let gy = group/side;
        let right = gx+1 < side && coded[group+1];
        let below = gy+1 < side && coded[group+side];
        let neighbors = right as usize + 2*below as usize;
        let middle = group != last && group != 0;
        if middle && c.bin(b, SIG_GROUP + 2*chroma as usize + (neighbors != 0) as usize)? == 0 {
            continue;
        }
        coded[group] = true;
        let mut indices = [0usize;16];
        let mut count = 0;
        let mut high = 0;
        let mut low = 0;
        let mut n = if group == last { last_pos+1 } else { 16 };
        while n > 0 {
            n -= 1;
            let pos = scan(n, 4, direction);
            if !(group == last && n == last_pos) && !(middle && n == 0 && count == 0) {
                // An explicitly coded group must have at least one nonzero;
                // group zero has no such obligation and codes DC explicitly.
                if c.bin(b, sig_context(log2, chroma, direction, neighbors, group, pos))? == 0 { continue; }
            }
            if count == 0 { high = n; }
            low = n;
            indices[count] = (gy*4 + pos/4)*width + gx*4 + pos%4;
            count += 1;
        }
        if count != 0 {
            let set = 2*(!chroma && group != 0) as usize + previous as usize;
            previous = levels(b, c, set, chroma, sign_hide && high-low >= 4, &indices[..count], coeff)?;
        }
    }
    Some(x == 0 && y == 0)
}
