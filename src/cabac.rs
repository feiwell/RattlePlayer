// H.264 §9.3 binary arithmetic decoding, 8-bit progressive 4:2:0.
// Outside the terminating state, 256 <= range <= 510 and offset < range.
use crate::bits::Bits;
use crate::cabac_tables::{INIT, LPS, TRANSITION};

pub struct Cabac {
    // Bit 6 is valMPS, the low six bits are pStateIdx.
    contexts: [u8; 460],
    range: usize,
    offset: usize,
}

impl Cabac {
    pub fn new(b: &mut Bits<'_>, intra: bool, init: usize, qp: usize) -> Option<Cabac> {
        if qp > 51 || (!intra && init > 2) { return None; }
        while b.pos % 8 != 0 {
            if !b.bit()? { return None; }
        }
        let base = if intra { 0 } else { (init+1)*460 };
        let mut decoder = Cabac { contexts: [0; 460], range: 0, offset: 0 };
        decoder.restart(b)?;
        for i in 0..460 {
            let params = INIT[base+i] as i32;
            let m = (params >> 8) - 128;
            let n = (params & 255) - 128;
            let pre = (((m * qp as i32) >> 4) + n).max(1).min(126);
            decoder.contexts[i] = if pre < 64 { (63-pre) as u8 } else { pre as u8 };
        }
        Some(decoder)
    }

    // After an I_PCM macroblock only the arithmetic engine restarts. The
    // caller has consumed the PCM alignment and all raw samples already.
    pub fn restart(&mut self, b: &mut Bits<'_>) -> Option<()> {
        if b.pos % 8 != 0 { return None; }
        self.offset = b.take(9)?;
        if self.offset >= 510 { return None; }
        self.range = 510;
        Some(())
    }

    // An MPS interval is at least 128, a nonterminal one at least 254.
    #[inline]
    fn renorm_once(&mut self, b: &mut Bits<'_>) -> Option<()> {
        if self.range < 256 {
            self.range <<= 1;
            self.offset = (self.offset << 1) | b.bit()? as usize;
        }
        Some(())
    }

    // A selected interval of 2..=508 needs 0..=7 bits. Pull these from
    // one aligned window without predicting whether the symbol was rare.
    // At EOF preserve the original updates, including partial consumption.
    #[inline(always)]
    fn renorm(&mut self, b: &mut Bits<'_>) -> Option<()> {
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
            self.range <<= 1;
            self.offset = (self.offset << 1) | b.bit()? as usize;
        }
        Some(())
    }

    #[inline(always)]
    pub fn bin(&mut self, b: &mut Bits<'_>, ctx: usize) -> Option<usize> {
        if ctx >= 460 || ctx == 276 || self.range == 0 { return None; }
        let packed = self.contexts[ctx];
        let state = (packed & 63) as usize;
        let mps = packed >> 6;
        let lps = LPS[4*state + ((self.range >> 6) & 3)] as usize;
        let split = self.range - lps;
        // The saturated MPS keeps its context. Runs of the same symbol
        // can skip the window load and usually consume no bit at all.
        if state == 62 && self.offset < split {
            self.range = split;
            self.renorm_once(b)?;
            return Some(mps as usize);
        }
        let rare = self.offset >= split;
        self.offset -= if rare { split } else { 0 };
        self.range = if rare { lps } else { split };
        let next_mps = mps ^ ((state == 0) & rare) as u8;
        self.contexts[ctx] = (next_mps << 6) | TRANSITION[2*state + rare as usize];
        self.renorm(b)?;
        Some(mps as usize ^ rare as usize)
    }

    pub fn bypass(&mut self, b: &mut Bits<'_>) -> Option<usize> {
        if self.range == 0 { return None; }
        let x = (self.offset << 1) | b.bit()? as usize;
        let bit = (x >= self.range) as usize;
        self.offset = x - bit*self.range;
        Some(bit)
    }

    pub fn terminate(&mut self, b: &mut Bits<'_>) -> Option<usize> {
        if self.range == 0 { return None; }
        self.range -= 2;
        if self.offset >= self.range {
            self.range = 0;
            return Some(1);
        }
        self.renorm_once(b)?;
        Some(0)
    }
}
