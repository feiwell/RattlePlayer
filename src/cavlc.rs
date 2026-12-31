// CAVLC for frame-coded 8-bit 4:2:0. ITU-T H.264 (08/2021), §9.2.
// Numeric prefix trees derived directly from normative bit patterns in
// Tables 9-5, 9-7, 9-8, 9-9 (2x2), and 9-10. No reference codec code.
// https://www.itu.int/rec/T-REC-H.264-202108-S/en
use crate::bits::Bits;

// Each tree starts at an even index. Children are offsets into EDGES;
// -(symbol+1) denotes a leaf and -128 denotes an unassigned prefix.
// Token symbols pack (TotalCoeff << 2) | TrailingOnes. Other symbols
// give the decoded zero count directly.
static ROOTS: [usize; 29] = [
    0, 124, 248, 372, // coeff_token: 0..1, 2..3, 4..7, chroma DC
    398, 430, 458, 484, 508, 530, 550, 568, 584, 598, 610, 620, 628, 634, 638, // total_zeros: 4x4
    640, 646, 650, // total_zeros: chroma DC
    652, 654, 658, 664, 672, 682, 694, // run_before: zerosLeft = 1..6, >6
];

static EDGES: [i16; 724] = [
    // coeff_token
    2, -1, 4, -6, 6, -11, 8, 120, 10, 116, 12, 110, 14, 104, 16, 98,
    18, 92, 20, 78, 22, 64, 24, 50, 26, 36, 28, 30, -128, -54, 32, 34,
    -65, -67, -66, -61, 38, 44, 40, 42, -68, -63, -62, -57, 46, 48, -64, -59,
    -58, -53, 52, 58, 54, 56, -60, -55, -50, -49, 60, 62, -56, -51, -46, -45,
    66, 72, 68, 70, -52, -47, -42, -41, 74, 76, -48, -43, -38, -37, 80, 86,
    82, 84, -33, -39, -34, -29, 88, 90, -44, -35, -30, -25, 94, 96, -40, -31,
    -26, -21, 100, 102, -36, -27, -22, -17, 106, 108, -32, -23, -18, -13, 112, 114,
    -28, -19, -14, -9, 118, -20, -24, -15, 122, -16, -10, -5,
    126, 246, 128, 242, 130, 232, 132, 226, 134, 220, 136, 214, 138, 208, 140, 194,
    142, 180, 144, 166, 146, 156, 148, 150, -128, -64, 152, 154, -68, -67, -66, -65,
    158, 164, 160, 162, -62, -61, -63, -58, -59, -57, 168, 174, 170, 172, -60, -55,
    -54, -53, 176, 178, -56, -51, -50, -49, 182, 188, 184, 186, -45, -47, -46, -41,
    190, 192, -52, -43, -42, -37, 196, 202, 198, 200, -48, -39, -38, -33, 204, 206,
    -44, -35, -34, -29, 210, 212, -40, -31, -30, -25, 216, 218, -21, -27, -26, -17,
    222, 224, -36, -23, -22, -13, 228, 230, -32, -19, -18, -9, 234, 240, 236, 238,
    -28, -15, -14, -5, -24, -10, 244, -11, -20, -16, -6, -1,
    250, 358, 252, 344, 254, 330, 256, 316, 258, 302, 260, 288, 262, 276, 264, 270,
    266, 268, -128, -65, -68, -67, 272, 274, -66, -61, -64, -63, 278, 284, 280, 282,
    -62, -57, -60, -59, 286, -54, -58, -53, 290, 296, 292, 294, -49, -55, -50, -45,
    298, 300, -56, -51, -46, -41, 304, 310, 306, 308, -52, -47, -42, -37, 312, 314,
    -48, -43, -38, -33, 318, 324, 320, 322, -29, -25, -39, -21, 326, 328, -44, -35,
    -34, -17, 332, 338, 334, 336, -13, -31, -30, -9, 340, 342, -40, -27, -26, -5,
    346, 352, 348, 350, -22, -23, -18, -19, 354, 356, -14, -36, -15, -10, 360, 366,
    362, 364, -32, -28, -24, -20, 368, 370, -16, -11, -6, -1,
    374, -6, 376, -1, 378, -11, 380, 392, 382, 390, 384, 388, -20, 386, -19, -18,
    -15, -14, -17, -13, 394, 396, -9, -16, -10, -5,
    // total_zeros (4x4)
    400, -1, 402, 428, 404, 426, 406, 424, 408, 422, 410, 420, 412, 418, 414, 416,
    -128, -16, -15, -14, -13, -12, -11, -10, -9, -8, -7, -6, -5, -4, -3, -2,
    432, 452, 434, 448, 436, 446, 438, 444, 440, 442, -15, -14, -13, -12, -11, -10,
    -9, -8, 450, -5, -7, -6, 454, 456, -4, -3, -2, -1,
    460, 478, 462, 474, 464, 472, 466, 470, 468, -13, -14, -12, -11, -10, -9, -6,
    476, -8, -5, -1, 480, 482, -7, -4, -3, -2,
    486, 502, 488, 498, 490, 496, 492, 494, -13, -12, -11, -1, -10, -8, 500, -9,
    -4, -3, 504, 506, -7, -6, -5, -2,
    510, 524, 512, 520, 514, 518, 516, -11, -12, -10, -9, -3, 522, -8, -2, -1,
    526, 528, -7, -6, -5, -4,
    532, 544, 534, 542, 536, -10, 538, -9, 540, -2, -11, -1, -8, -7, 546, 548,
    -6, -5, -4, -3,
    552, 564, 554, 562, 556, -9, 558, -8, 560, -2, -10, -1, -7, -5, 566, -6,
    -4, -3,
    570, 582, 572, 580, 574, -8, 576, -2, 578, -3, -9, -1, -7, -4, -6, -5,
    586, 596, 588, -7, 590, -6, 592, -3, 594, -8, -2, -1, -5, -4,
    600, 608, 602, -6, 604, -3, 606, -7, -2, -1, -5, -4,
    612, -5, 614, 618, 616, -3, -1, -2, -4, -6,
    622, -4, 624, -3, 626, -5, -1, -2,
    630, -3, 632, -4, -1, -2,
    636, -3, -1, -2,
    -1, -2,
    // total_zeros (2x2)
    642, -1, 644, -2, -4, -3,
    648, -1, -3, -2,
    -2, -1,
    // run_before
    -2, -1,
    656, -1, -3, -2,
    660, 662, -4, -3, -2, -1,
    666, 670, 668, -3, -5, -4, -2, -1,
    674, 680, 676, 678, -6, -5, -4, -3, -2, -1,
    684, 690, 686, 688, -2, -3, -5, -4, 692, -1, -7, -6,
    696, 718, 698, 716, 700, -7, 702, -8, 704, -9, 706, -10, 708, -11, 710, -12,
    712, -13, 714, -14, -128, -15, -6, -5, 720, 722, -4, -3, -2, -1,
];

fn symbol(b: &mut Bits<'_>, table: usize) -> Option<usize> {
    let mut node = ROOTS[table];
    // Even the longest coeff_token has at most 16 bits. Do not read ahead
    // into RBSP trailing bits just to look up a short codeword.
    for _ in 0..16 {
        let child = EDGES[node + (b.bit()? as usize)];
        if child == -128 { return None; }
        if child < 0 { return Some((-child - 1) as usize); }
        node = child as usize;
    }
    None
}

fn token(b: &mut Bits<'_>, nc: i32) -> Option<usize> {
    if nc >= 8 {
        // Six-bit codes enumerate TotalCoeff starting at 1, except 000011.
        let code = b.take(6)?;
        return Some(if code == 3 { 0 } else { code + 4 });
    }
    let table = if nc == -1 { 3 } else if nc < 2 { 0 } else if nc < 4 { 1 } else { 2 };
    symbol(b, table)
}

fn level(b: &mut Bits<'_>, suffix: usize, skip_one: bool, high: bool) -> Option<i32> {
    let mut prefix = 0usize;
    while !b.bit()? {
        prefix += 1;
        // Baseline/Main cap level_prefix at 15. In 8-bit High the
        // extension from prefix 20 on already exceeds a signed 16-bit level.
        if prefix > 19 || (prefix > 15 && !high) { return None; }
    }
    let width = if prefix >= 15 { prefix-3 } else if prefix == 14 && suffix == 0 { 4 } else { suffix };
    let mut code = (prefix.min(15) << suffix) + b.take(width)?;
    if prefix >= 15 && suffix == 0 { code += 15; }
    if prefix >= 16 { code += (1usize << width) - 4096; }
    if skip_one { code += 2; }
    let magnitude = (code / 2 + 1) as i32;
    let value = if code & 1 == 0 { magnitude } else { -magnitude };
    if value < -32768 || value > 32767 { return None; }
    Some(value)
}

// Progressive inverse scan. For AC-only blocks leave coeff[0] available for
// the separately transformed DC component. Chroma DC uses a flat 2x2 raster.
static SCAN: [usize; 16] = [0, 1, 4, 8, 5, 2, 3, 6, 9, 12, 13, 10, 7, 11, 14, 15];

pub fn block(b: &mut Bits<'_>, nc: i32, max: usize, high: bool) -> Option<([i32; 16], usize)> {
    if max == 4 {
        if nc != -1 { return None; }
    } else if (max != 15 && max != 16) || nc < 0 || nc > 16 {
        return None;
    }
    let packed = token(b, nc)?;
    let total = packed >> 2;
    let ones = packed & 3;
    if total > max || ones > total { return None; }
    let mut out = [0i32; 16];
    if total == 0 { return Some((out, 0)); }

    let mut levels = [0i32; 16];
    for i in 0..ones {
        levels[i] = if b.bit()? { -1 } else { 1 };
    }
    let mut suffix = if total > 10 && ones < 3 { 1usize } else { 0usize };
    for i in ones..total {
        let v = level(b, suffix, i == ones && ones < 3, high)?;
        levels[i] = v;
        if suffix == 0 { suffix = 1; }
        if suffix < 6 && v.abs() > (3i32 << (suffix - 1)) { suffix += 1; }
    }

    let mut zeros = 0;
    if total < max {
        let base = if max == 4 { 19 } else { 4 };
        zeros = symbol(b, base + total - 1)?;
        if zeros > max - total { return None; }
    }
    // Levels arrive from the last occupied position backwards. At each
    // step that position equals remaining nonzeros + remaining zeros - 1.
    for i in 0..total {
        let pos = total - i - 1 + zeros;
        let index = if max == 4 { pos } else { SCAN[pos + (16 - max)] };
        out[index] = levels[i];
        if zeros > 0 && i + 1 < total {
            let run = symbol(b, 22 + zeros.min(7) - 1)?;
            if run > zeros { return None; }
            zeros -= run;
        }
    }
    Some((out, total))
}
