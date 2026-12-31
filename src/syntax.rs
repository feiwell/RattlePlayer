// H.264 clauses 9.3.2 and 9.3.3: progressive 4:2:0 syntax binarization.
// Entropy state is per slice, not per picture buffer. Public coordinates for
// residual blocks are in the current plane's 4x4 raster, even for 8x8/DC.
use crate::bits::Bits;
use crate::cabac::Cabac;

const SKIP: u8 = 1;
const DIRECT: u8 = 2;
const INTRA: u8 = 4;
const LARGE: u8 = 8; // I_16x16 or I_PCM (context for I-slice mb_type)
const EIGHT: u8 = 16;
const CHROMA: u8 = 32;

// Zig-zag scan for ordinary frames. 15-value AC blocks omit the first entry.
const SCAN4: [u8;16] = [0,1,4,8,5,2,3,6,9,12,13,10,7,11,14,15];
const SCAN8: [u8;64] = [
    0,1,8,16,9,2,3,10,17,24,32,25,18,11,4,5,
    12,19,26,33,40,48,41,34,27,20,13,6,7,14,21,28,
    35,42,49,56,57,50,43,36,29,22,15,23,30,37,44,51,
    58,59,52,45,38,31,39,46,53,60,61,54,47,55,62,63,
];

// Table 9-43: position-dependent offsets for significant_coeff_flag in 8x8.
const SIG8: [usize;63] = [
    0,1,2,3,4,5,5,4,4,3,3,4,4,4,5,5,
    4,4,4,4,3,3,6,7,7,7,8,9,10,9,8,7,
    7,6,11,12,13,11,6,7,8,9,14,10,9,8,6,11,
    12,13,11,6,9,14,10,9,11,12,13,11,14,10,12,
];

fn last8(i: usize) -> usize {
    if i == 0 { 0 } else if i < 16 { 1 } else if i < 32 { 2 }
    else if i < 40 { 3 } else if i < 48 { 4 } else { 5 + (i-48)/4 }
}

pub struct Syntax {
    cabac: Cabac,
    cols: usize,
    rows: usize,
    first: usize,
    slice: usize,
    flags: Vec<u8>,
    patterns: Vec<usize>,
    // Per macroblock: 16 Y, 4 Cb, 4 Cr raster bits, followed by 3 DC bits.
    coded: Vec<u32>,
    prev_delta: bool,
    this_delta: bool,
}

impl Syntax {
    // slice = 0 (P), 1 (B), 2 (I). Rattle handles the bounds checks in this dialect.
    pub fn new(b: &mut Bits<'_>, cols: usize, rows: usize, slice: usize,
               init: usize, qp: usize, first: usize, end: usize) -> Option<Syntax> {
        if cols == 0 || rows == 0 || cols > 256 || rows > 135 || slice > 2
            || first >= end || end > cols*rows { return None; }
        let cabac = Cabac::new(b, slice == 2, init, qp)?;
        let total = end-first;
        let mut flags = Vec::new();
        let mut patterns = Vec::new();
        let mut coded = Vec::new();
        flags.resize(total, 0u8);
        patterns.resize(total, 0usize);
        coded.resize(total, 0u32);
        Some(Syntax { cabac, cols, rows, first, slice, flags, patterns, coded,
                      prev_delta: false, this_delta: false })
    }

    // Only public entry points take picture addresses. In local coordinates
    // the top neighbor exists iff mb >= cols, even for a partial first row.
    fn local(&self, mb: usize) -> Option<usize> {
        if mb < self.first || mb-self.first >= self.flags.len() { return None; }
        Some(mb-self.first)
    }

    fn has_left(&self, mb: usize) -> bool {
        mb != 0 && (self.first+mb) % self.cols != 0
    }

    // Count available left/top macroblocks matching a flag condition.
    fn neighbors(&self, mb: usize, flag: u8, set: bool) -> usize {
        let mut n = 0;
        if self.has_left(mb) && (self.flags[mb-1] & flag != 0) == set { n += 1; }
        if mb >= self.cols && (self.flags[mb-self.cols] & flag != 0) == set { n += 1; }
        n
    }

    pub fn skip(&mut self, b: &mut Bits<'_>, mb: usize) -> Option<bool> {
        let mb = self.local(mb)?;
        if self.slice == 2 { return None; }
        let ctx = 11 + self.slice*13 + self.neighbors(mb, SKIP, false);
        let skip = self.cabac.bin(b, ctx)? != 0;
        if skip { self.flags[mb] = SKIP | DIRECT; }
        Some(skip)
    }

    fn intra_type(&mut self, b: &mut Bits<'_>, mb: usize, base: usize) -> Option<usize> {
        let i = self.slice == 2;
        let inc = if i { self.neighbors(mb, LARGE, true) } else { 0 };
        self.flags[mb] = INTRA;
        if self.cabac.bin(b, base+inc)? == 0 { return Some(0); }
        self.flags[mb] |= LARGE;
        if self.cabac.terminate(b)? != 0 {
            self.patterns[mb] = 47;
            return Some(25);
        }
        let ctx = if i { base+3 } else { base+1 };
        let luma = self.cabac.bin(b, ctx)?;
        let mut chroma = self.cabac.bin(b, ctx+1)?;
        if chroma != 0 { chroma += self.cabac.bin(b, ctx+1+i as usize)?; }
        let pred = 2*self.cabac.bin(b, ctx+2+i as usize)? + self.cabac.bin(b, ctx+2+2*(i as usize))?;
        self.patterns[mb] = 15*luma + 16*chroma;
        Some(1 + 12*luma + 4*chroma + pred)
    }

    pub fn mb_type(&mut self, b: &mut Bits<'_>, mb: usize) -> Option<usize> {
        let mb = self.local(mb)?;
        if self.slice == 2 { return self.intra_type(b, mb, 3); }
        if self.slice == 0 {
            if self.cabac.bin(b, 14)? != 0 { return Some(5 + self.intra_type(b, mb, 17)?); }
            if self.cabac.bin(b, 15)? == 0 { return Some(3*self.cabac.bin(b, 16)?); }
            return Some(2-self.cabac.bin(b, 17)?);
        }
        let inc = self.neighbors(mb, DIRECT, false);
        if self.cabac.bin(b, 27+inc)? == 0 {
            self.flags[mb] = DIRECT;
            return Some(0);
        }
        if self.cabac.bin(b, 30)? == 0 { return Some(1+self.cabac.bin(b, 32)?); }
        let mut code = self.cabac.bin(b, 31)?;
        for _ in 0..3 { code = 2*code + self.cabac.bin(b, 32)?; }
        match code {
            13 => Some(23+self.intra_type(b, mb, 32)?),
            14 => Some(11),
            15 => Some(22),
            _ => if code < 8 { Some(3+code) } else { Some(2*code-4 + self.cabac.bin(b, 32)?) },
        }
    }

    pub fn sub_mb_type(&mut self, b: &mut Bits<'_>) -> Option<usize> {
        if self.slice == 0 {
            if self.cabac.bin(b, 21)? != 0 { return Some(0); }
            if self.cabac.bin(b, 22)? == 0 { return Some(1); }
            return Some(3-self.cabac.bin(b, 23)?);
        }
        if self.cabac.bin(b, 36)? == 0 { return Some(0); }
        if self.cabac.bin(b, 37)? == 0 { return Some(1+self.cabac.bin(b, 39)?); }
        let mut first = 3;
        if self.cabac.bin(b, 38)? != 0 {
            if self.cabac.bin(b, 39)? != 0 { return Some(11+self.cabac.bin(b, 39)?); }
            first = 7;
        }
        Some(first + 2*self.cabac.bin(b, 39)? + self.cabac.bin(b, 39)?)
    }

    pub fn ref_idx(&mut self, b: &mut Bits<'_>, inc: usize) -> Option<usize> {
        if inc > 3 { return None; }
        let mut ctx = 54 + inc;
        let mut index = 0;
        while self.cabac.bin(b, ctx)? != 0 {
            index += 1;
            if index >= 16 { return None; }
            ctx = if index == 1 { 58 } else { 59 };
        }
        Some(index)
    }

    // UEGk suffix: bypass-coded unary prefix followed by k+prefix payload bits.
    fn suffix(&mut self, b: &mut Bits<'_>, k: usize) -> Option<usize> {
        let mut width = k;
        while self.cabac.bypass(b)? != 0 {
            width += 1;
            if width > 16 { return None; }
        }
        let mut v = 1usize;
        for _ in 0..width { v = 2*v + self.cabac.bypass(b)?; }
        Some(v - (1usize << k))
    }

    pub fn mvd(&mut self, b: &mut Bits<'_>, axis: usize, sum: usize) -> Option<i32> {
        if axis > 1 { return None; }
        let ctx = 40 + axis*7;
        let inc = if sum < 3 { 0 } else if sum <= 32 { 1 } else { 2 };
        if self.cabac.bin(b, ctx+inc)? == 0 { return Some(0); }
        let mut v = 1usize;
        while v < 9 && self.cabac.bin(b, ctx + 2 + v.min(4))? != 0 { v += 1; }
        if v == 9 { v += self.suffix(b, 3)?; }
        let value = v as i32;
        Some(if self.cabac.bypass(b)? != 0 { -value } else { value })
    }

    pub fn transform(&mut self, b: &mut Bits<'_>, mb: usize) -> Option<bool> {
        let mb = self.local(mb)?;
        let ctx = 399 + self.neighbors(mb, EIGHT, true);
        let eight = self.cabac.bin(b, ctx)? != 0;
        if eight { self.flags[mb] |= EIGHT; }
        Some(eight)
    }

    pub fn mode(&mut self, b: &mut Bits<'_>) -> Option<usize> {
        if self.cabac.bin(b, 68)? != 0 { return Some(8); }
        let mut mode = 0;
        for k in 0..3 { mode |= self.cabac.bin(b, 69)? << k; }
        Some(mode)
    }

    pub fn chroma(&mut self, b: &mut Bits<'_>, mb: usize) -> Option<usize> {
        let mb = self.local(mb)?;
        let ctx = 64 + self.neighbors(mb, CHROMA, true);
        if self.cabac.bin(b, ctx)? == 0 { return Some(0); }
        self.flags[mb] |= CHROMA;
        let mut mode = 1;
        while mode < 3 && self.cabac.bin(b, 67)? != 0 { mode += 1; }
        Some(mode)
    }

    pub fn cbp(&mut self, b: &mut Bits<'_>, mb: usize) -> Option<usize> {
        let mb = self.local(mb)?;
        // Missing neighbor: luma terms default to one, chroma to zero.
        let a = if self.has_left(mb) { self.patterns[mb-1] } else { 15 };
        let t = if mb < self.cols { 15 } else { self.patterns[mb-self.cols] };
        let mut code = 0;
        for i in 0..4 {
            let left = if i%2 == 0 { (a >> (i+1)) & 1 } else { (code >> (i-1)) & 1 };
            let top = if i < 2 { (t >> (i+2)) & 1 } else { (code >> (i-2)) & 1 };
            code |= self.cabac.bin(b, 76-left-2*top)? << i;
        }
        let first = 77 + (a >= 16) as usize + 2*((t >= 16) as usize);
        if self.cabac.bin(b, first)? != 0 {
            let second = 81 + (a >= 32) as usize + 2*((t >= 32) as usize);
            code += (1+self.cabac.bin(b, second)?) * 16;
        }
        self.patterns[mb] = code;
        Some(code)
    }

    pub fn delta(&mut self, b: &mut Bits<'_>) -> Option<i32> {
        if self.cabac.bin(b, 60 + self.prev_delta as usize)? == 0 { return Some(0); }
        self.this_delta = true;
        let mut code = 1i32;
        while self.cabac.bin(b, if code == 1 { 62 } else { 63 })? != 0 {
            code += 1;
            if code > 52 { return None; }
        }
        Some(if code & 1 == 0 { -(code/2) } else { (code+1)/2 })
    }

    pub fn finish(&mut self, b: &mut Bits<'_>, mb: usize, last: bool) -> Option<()> {
        let mb = self.local(mb)?;
        if (mb+1 == self.flags.len()) != last || (self.cabac.terminate(b)? != 0) != last { return None; }
        self.prev_delta = self.this_delta;
        self.this_delta = false;
        Some(())
    }

    pub fn pcm(&mut self, b: &mut Bits<'_>, mb: usize) -> Option<()> {
        let mb = self.local(mb)?;
        if b.pos % 8 != 0 { return None; }
        self.coded[mb] = (1u32 << 27) - 1;
        self.cabac.restart(b)
    }

    fn flag(&self, mb: usize, bit: usize) -> usize {
        ((self.coded[mb] >> bit) & 1) as usize
    }

    // The macroblock DC grid is separate from the AC grid. A skipped or
    // uncoded transform leaves its zero-initialized flag untouched.
    fn coded_flag(&mut self, b: &mut Bits<'_>, cat: usize, plane: usize, x: usize, y: usize) -> Option<bool> {
        let side = if plane == 0 { 4 } else { 2 };
        if x >= side*self.cols || y >= side*self.rows { return None; }
        let mb = self.local(x/side + (y/side)*self.cols)?;
        let dc = cat == 0 || cat == 3;
        let base = if plane == 0 { 0 } else { 12+4*plane };
        let at = if dc { 24+plane } else { base + (y%side)*side + x%side };
        if cat == 5 {
            if (x|y) & 1 != 0 { return None; }
            self.coded[mb] |= 0x33u32 << at;
            return Some(true);
        }
        let missing = (self.flags[mb] & INTRA != 0) as usize;
        let a = if !dc && x%side != 0 { self.flag(mb, at-1) }
            else if self.has_left(mb) { self.flag(mb-1, if dc { at } else { at+side-1 }) }
            else { missing };
        let t = if !dc && y%side != 0 { self.flag(mb, at-side) }
            else if mb >= self.cols { self.flag(mb-self.cols, if dc { at } else { at+side*(side-1) }) }
            else { missing };
        if self.cabac.bin(b, 85+4*cat+a+2*t)? == 0 { return Some(false); }
        self.coded[mb] |= 1u32 << at;
        Some(true)
    }

    pub fn block(&mut self, b: &mut Bits<'_>, cat: usize, plane: usize, x: usize,
                 y: usize) -> Option<([i32;64], usize)> {
        if cat > 5 || plane > 2 || ((cat == 3 || cat == 4) != (plane != 0)) { return None; }
        let mut out = [0i32; 64];
        if !self.coded_flag(b, cat, plane, x, y)? { return Some((out, 0)); }
        let n = [16usize,15,16,4,15,64][cat];
        let sig = [105usize,120,134,149,152,402][cat];
        let end = [166usize,181,195,210,213,417][cat];
        let level = [227usize,237,247,257,266,426][cat];
        let mut indexes = [0u8;64];
        let mut count = 0;
        for i in 0..n {
            let inc = if n == 64 && i < 63 { SIG8[i] } else { i };
            if i+1 == n || self.cabac.bin(b, sig+inc)? != 0 {
                indexes[count] = if n == 64 { SCAN8[i] } else if n == 4 { i as u8 }
                                 else { SCAN4[i + (16-n)] };
                count += 1;
                if i+1 == n || self.cabac.bin(b, end + (if n == 64 { last8(i) } else { i }))? != 0 { break; }
            }
        }
        // Levels and signs are coded in reverse significance order.
        let mut ones = 0usize;
        let mut larger = 0usize;
        let mut j = count;
        while j > 0 {
            j -= 1;
            let inc = if larger == 0 { 1 + ones.min(3) } else { 0 };
            let mut magnitude = 1;
            if self.cabac.bin(b, level + inc)? == 0 {
                ones += 1;
            } else {
                let ctx = level + 5 + larger.min(4);
                magnitude = 2;
                while magnitude < 15 && self.cabac.bin(b, ctx)? != 0 { magnitude += 1; }
                if magnitude == 15 { magnitude += self.suffix(b, 0)?; }
                larger += 1;
            }
            let v = magnitude as i32;
            out[indexes[j] as usize] = if self.cabac.bypass(b)? != 0 { -v } else { v };
        }
        Some((out, count))
    }
}
