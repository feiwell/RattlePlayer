// ATSC A/52 §7.9. One synthesis state per channel. AC-3 block switching
// changes the transform, not the window or the number of output samples.
use std::f64::consts::PI;

type Complex = (f64, f64);

fn unit(angle: f64) -> Complex {
    (angle.cos(), angle.sin())
}

fn product(a: Complex, b: Complex) -> Complex {
    (a.0*b.0-a.1*b.1, a.0*b.1+a.1*b.0)
}

// Half of the 512-sample KBD window, alpha=5. The cumulative Kaiser sum
// includes one extra endpoint (I0(0)=1) in the denominator only.
fn window() -> [f64; 256] {
    let mut w = [0.0; 256];
    let mut sum = 0.0;
    for i in 0..256 {
        let z = (5.0*PI/256.0)*(5.0*PI/256.0)*(i*(256-i)) as f64;
        let mut bessel = 1.0;
        for j in 0..40 {
            let k = 40-j;
            bessel = 1.0 + bessel*z/(k*k) as f64;
        }
        sum += bessel;
        w[i] = sum;
    }
    for x in &mut w { *x = (*x/(sum+1.0)).sqrt(); }
    w
}

pub struct Synth {
    roots: [Complex; 64],
    rotations: [Complex; 192],
    reversed: [usize; 128],
    window: [f64; 256],
    tail: [f64; 256],
}

impl Synth {
    pub fn new() -> Synth {
        let mut roots = [(0.0, 0.0); 64];
        let mut rotations = [(0.0, 0.0); 192];
        let mut reversed = [0usize; 128];
        for i in 0..128 {
            let phase = PI*(i as f64+0.125)/256.0;
            rotations[i] = unit(phase);
            if i < 64 {
                rotations[128+i] = unit(2.0*phase);
                roots[i] = unit(PI*i as f64/64.0);
            }
            reversed[i] = reversed[i/2]/2 + 64*(i%2);
        }
        Synth { roots, rotations, reversed, window: window(), tail: [0.0; 256] }
    }

    pub fn reset(&mut self) {
        self.tail = [0.0; 256];
    }

    // Unscaled DCT-IV via the positive-sign N/2-point FFT. Even bins are
    // paired with reversed odd bins. Two rotations split the phase term
    // pi*(j+k+1/4)/N surrounding the FFT's pi*4jk/N contribution.
    fn dct(&self, spectrum: &[f64; 256], lane: usize, output: &mut [f64]) {
        let n = output.len();
        let stride = 256/n;
        let rotation = if n == 256 { 0 } else { 128 };
        let mut fft = [(0.0, 0.0); 128];
        for j in 0..n/2 {
            let pair = (spectrum[2*j*stride+lane], -spectrum[(n-1-2*j)*stride+lane]);
            fft[self.reversed[j]/stride] = product(pair, self.rotations[rotation+j]);
        }
        let mut span = 1;
        while span < n/2 {
            let mut base = 0;
            while base < n/2 {
                for j in 0..span {
                    let a = fft[base+j];
                    let b = product(fft[base+j+span], self.roots[j*(64/span)]);
                    fft[base+j] = (a.0+b.0, a.1+b.1);
                    fft[base+j+span] = (a.0-b.0, a.1-b.1);
                }
                base += 2*span;
            }
            span *= 2;
        }
        for j in 0..n/2 {
            let v = product(fft[j], self.rotations[rotation+j]);
            output[2*j] = v.0;
            output[n-1-2*j] = v.1;
        }
    }

    // Input: normalized mantissa * 2^(-exponent), still interleaved for
    // short blocks. Output: signed full-scale PCM, unclipped for downmix.
    pub fn block(&mut self, spectrum: &[f64; 256], short: bool) -> Option<[f64; 256]> {
        let mut dct = [0.0; 256];
        if short {
            // Even coefficients drive the leading half, odd the trailing
            // half. The latter has an extra 128-sample phase shift.
            self.dct(spectrum, 0, &mut dct[..128]);
            self.dct(spectrum, 1, &mut dct[128..]);
        } else {
            self.dct(spectrum, 0, &mut dct);
        }
        let mut pcm = [0.0; 256];
        let mut next = [0.0; 256];
        let front = if short { 0 } else { 128 };
        for i in 0..128 {
            // The first half is antisymmetric, the second symmetric. Fold
            // the transform's -2 gain into the window and overlap directly.
            let j = 255-i;
            let a = -2.0*dct[front+i];
            let b = 2.0*dct[j-front];
            pcm[i] = self.tail[i] + a*self.window[i];
            pcm[j] = self.tail[j] - a*self.window[j];
            next[i] = b*self.window[j];
            next[j] = b*self.window[i];
            if !pcm[i].is_finite() || !pcm[j].is_finite() || !b.is_finite() { return None; }
        }
        self.tail = next;
        Some(pcm)
    }
}
