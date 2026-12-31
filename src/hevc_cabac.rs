// HEVC Main, ITU-T H.265 §9.3. The initValue numbers are rearranged from
// HM ContextTables.h, (c) 2010-2015 ITU/ISO/IEC, BSD (docs/HEVC-TABLES.md).
// Probability ranges and transitions are the same as in H.264.
use crate::bits::Bits;
use crate::cabac_tables::{LPS, TRANSITION};

pub const SAO_MERGE: usize = 0;
pub const SAO_TYPE: usize = 1;
pub const SPLIT_CU: usize = 2;
pub const TRANSQUANT_BYPASS: usize = 5;
pub const SKIP: usize = 6;
pub const QP_DELTA: usize = 9;
pub const PRED_MODE: usize = 12;
pub const PART_MODE: usize = 13;
pub const PREV_INTRA: usize = 17;
pub const INTRA_CHROMA: usize = 18;
pub const MERGE_FLAG: usize = 20;
pub const MERGE_IDX: usize = 21;
pub const INTER_DIR: usize = 22;
pub const REF_L0: usize = 27;
pub const REF_L1: usize = 29;
pub const MVD0: usize = 31;
pub const MVD1: usize = 33;
pub const MVP: usize = 35;
pub const ROOT_CBF: usize = 36;
pub const SPLIT_TU: usize = 37;
pub const CBF_LUMA: usize = 40;
pub const CBF_CHROMA: usize = 42;
pub const TRANSFORM_SKIP: usize = 47;
pub const LAST_X: usize = 53;
pub const LAST_Y: usize = 71;
pub const SIG_GROUP: usize = 89;
pub const SIG: usize = 93;
pub const GREATER1: usize = 137;
pub const GREATER2: usize = 161;
const COUNT: usize = GREATER2+6;
pub(crate) type States = [u8;COUNT];

// Rows are initType 0 (I), 1 (P), 2 (B), after applying cabac_init_flag.
// Store last-coordinate values once. X and Y still evolve independently.
const LAST: [[u8;18];3] = [
    [110,110,124,125,140,153,125,127,140,109,111,143,127,111,79,108,123,63],
    [125,110,94,110,95,79,125,111,110,78,110,111,111,95,94,108,123,108],
    [125,110,124,110,95,94,125,111,111,79,125,126,111,111,79,108,123,93],
];
const SIGNIFICANCE: [[u8;42];3] = [
    [111,111,125,110,110,94,124,108,124,107,125,141,179,153,125,107,125,141,179,153,125,107,125,141,179,153,125,
     140,139,182,182,152,136,152,136,153,136,139,111,136,139,111],
    [155,154,139,153,139,123,123,63,153,166,183,140,136,153,154,166,183,140,136,153,154,166,183,140,136,153,154,
     170,153,123,123,107,121,107,121,167,151,183,140,151,183,140],
    [170,154,139,153,139,123,123,63,124,166,183,140,136,153,154,166,183,140,136,153,154,166,183,140,136,153,154,
     170,153,138,138,122,121,122,121,167,151,183,140,151,183,140],
];
const ONE: [[u8;24];3] = [
    [140,92,137,138,140,152,138,139,153,74,149,92,139,107,122,152,140,179,166,182,140,227,122,197],
    [154,196,196,167,154,152,167,182,182,134,149,136,153,121,136,137,169,194,166,167,154,167,137,182],
    [154,196,167,167,154,152,167,182,182,134,149,136,153,121,136,122,169,208,166,167,154,152,167,182],
];

fn states(init: usize, qp: usize) -> [u8;COUNT] {
    // Neutral initialization for unused slots and the context groups with
    // zero slope and intercept 64. No range-extension syntax in Main.
    let mut s = [154u8;COUNT];
    s[SAO_MERGE] = 153;
    s[SAO_TYPE] = [200,185,160][init];
    s[TRANSQUANT_BYPASS] = 154;
    s[QP_DELTA] = 154;
    s[PREV_INTRA] = [184,154,183][init];
    s[INTRA_CHROMA] = [63,152,152][init];
    s[INTRA_CHROMA+1] = 139;
    if init == 0 {
        s[SPLIT_CU..SPLIT_CU+3].copy_from_slice(&[139,141,157]);
        s[PART_MODE] = 184;
        s[CBF_LUMA..CBF_LUMA+2].copy_from_slice(&[111,141]);
        s[CBF_CHROMA..CBF_CHROMA+3].copy_from_slice(&[94,138,182]);
        s[SIG_GROUP..SIG_GROUP+4].copy_from_slice(&[91,171,134,141]);
    } else {
        s[SPLIT_CU..SPLIT_CU+3].copy_from_slice(&[107,139,126]);
        s[SKIP..SKIP+3].copy_from_slice(&[197,185,201]);
        s[PRED_MODE] = if init == 1 { 149 } else { 134 };
        s[PART_MODE+1] = 139;
        s[MERGE_FLAG] = if init == 1 { 110 } else { 154 };
        s[MERGE_IDX] = if init == 1 { 122 } else { 137 };
        s[INTER_DIR..INTER_DIR+5].copy_from_slice(&[95,79,63,31,31]);
        s[REF_L0..REF_L0+2].copy_from_slice(&[153,153]);
        s[REF_L1..REF_L1+2].copy_from_slice(&[153,153]);
        let mvd = [if init == 1 { 140 } else { 169 },198];
        s[MVD0..MVD0+2].copy_from_slice(&mvd);
        s[MVD1..MVD1+2].copy_from_slice(&mvd);
        s[MVP] = 168;
        s[ROOT_CBF] = 79;
        s[CBF_LUMA..CBF_LUMA+2].copy_from_slice(&[153,111]);
        s[CBF_CHROMA..CBF_CHROMA+3].copy_from_slice(&[149,if init == 1 { 107 } else { 92 },167]);
        s[SIG_GROUP..SIG_GROUP+4].copy_from_slice(&[121,140,61,154]);
    }
    s[SPLIT_TU..SPLIT_TU+3].copy_from_slice(&[[153,138,138],[124,138,94],[224,167,122]][init]);
    s[TRANSFORM_SKIP..TRANSFORM_SKIP+2].copy_from_slice(&[139,139]);
    s[LAST_X..LAST_X+18].copy_from_slice(&LAST[init]);
    s[LAST_Y..LAST_Y+18].copy_from_slice(&LAST[init]);
    s[SIG..SIG+42].copy_from_slice(&SIGNIFICANCE[init]);
    s[GREATER1..GREATER1+24].copy_from_slice(&ONE[init]);
    s[GREATER2..].copy_from_slice(&[[138,153,136,167,152,152],
        [107,167,91,122,107,167],[107,167,91,107,107,167]][init]);
    for v in &mut s {
        let slope = (*v >> 4) as i32 * 5 - 45;
        let base = (*v & 15) as i32 * 8 - 16;
        let p = (base + ((slope * qp as i32) >> 4)).max(1).min(126) as u8;
        // Context byte: 2*pStateIdx + valMPS.
        *v = if p < 64 { (63-p)*2 } else { (p-64)*2+1 };
    }
    s
}

pub struct Cabac {
    contexts: [u8;COUNT],
    range: usize,
    offset: usize,
}

impl Cabac {
    pub fn new(b: &mut Bits<'_>, init: usize, qp: usize) -> Option<Cabac> {
        if init > 2 || qp > 51 || b.pos%8 != 0 { return None; }
        let offset = b.take(9)?;
        if offset >= 510 { return None; }
        Some(Cabac { contexts: states(init, qp), range: 510, offset })
    }

    // Wavefront synchronization copies the adaptive models only, never the
    // arithmetic interval. The caller selects the row's byte-aligned substream.
    pub fn save(&self) -> [u8;COUNT] { self.contexts }

    pub fn restart_row(&mut self, b: &mut Bits<'_>, saved: &[u8;COUNT]) -> Option<()> {
        if b.pos%8 != 0 { return None; }
        for &state in saved {
            if state > 125 { return None; }
        }
        let offset = b.take(9)?;
        if offset >= 510 { return None; }
        self.contexts = *saved;
        self.offset = offset;
        self.range = 510;
        Some(())
    }

    // A live range is normalized to [256,510]; the offset is strictly less
    // than the range. A terminated engine has zero range and cannot restart.
    // MPS and non-terminal intervals are at least 128 before normalization.
    #[inline]
    fn normalize_once(&mut self, b: &mut Bits<'_>) -> Option<()> {
        if self.range < 256 {
            self.offset = 2*self.offset + b.bit()? as usize;
            self.range *= 2;
        }
        Some(())
    }

    fn normalize_lps(&mut self, b: &mut Bits<'_>) -> Option<()> {
        // LPS needs at most seven bits. Append an aligned byte and discard
        // its unused suffix. At EOF keep the original partial-consumption rule.
        let i = b.pos / 8;
        if i + 1 < b.data.len() && b.pos <= usize::MAX - 7 {
            let shift = (self.range.leading_zeros() - 256usize.leading_zeros()) as usize;
            let window = ((b.data[i] as usize) << 8) | b.data[i+1] as usize;
            let bits = (window >> (8 - b.pos % 8)) & 255;
            self.offset = ((self.offset << 8) | bits) >> (8 - shift);
            self.range <<= shift;
            b.pos += shift;
            return Some(());
        }
        while self.range < 256 {
            self.offset = 2*self.offset + b.bit()? as usize;
            self.range *= 2;
        }
        Some(())
    }

    pub fn bin(&mut self, b: &mut Bits<'_>, ctx: usize) -> Option<usize> {
        if ctx >= COUNT || self.range < 256 { return None; }
        let state = self.contexts[ctx] as usize;
        let column = (self.range >> 6) - 4;
        let lps = LPS[(state >> 1)*4 + column] as usize;
        let split = self.range - lps;
        let mps = state & 1;
        if self.offset < split {
            // Each LPS column leaves at least 128 for MPS. The MPS
            // transition increments pStateIdx until it reaches 62.
            self.range = split;
            self.normalize_once(b)?;
            self.contexts[ctx] = (state + 2 * (state < 124) as usize) as u8;
            return Some(mps);
        }
        self.offset -= split;
        self.range = lps;
        self.normalize_lps(b)?;
        let next = TRANSITION[state | 1];
        self.contexts[ctx] = next*2 + (mps ^ (state < 2) as usize) as u8;
        Some(mps ^ 1)
    }

    pub fn bypass(&mut self, b: &mut Bits<'_>) -> Option<usize> {
        if self.range < 256 { return None; }
        let x = 2*self.offset + b.bit()? as usize;
        let bit = (x >= self.range) as usize;
        self.offset = x - bit*self.range;
        Some(bit)
    }

    pub fn terminate(&mut self, b: &mut Bits<'_>) -> Option<usize> {
        if self.range < 256 { return None; }
        self.range -= 2;
        if self.offset < self.range {
            self.normalize_once(b)?;
            Some(0)
        } else {
            self.range = 0;
            Some(1)
        }
    }
}
