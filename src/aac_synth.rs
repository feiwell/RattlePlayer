// AAC-LC synthesis, one instance per channel. Short spectra arrive in window
// order, not in the bitstream's grouped scalefactor-band order.
use std::f64::consts::PI;

// Kaiser-Bessel derived half window. I0(x) = sum (x^2/4)^k / (k!)^2;
// here |x| <= 6*pi. Include the last Kaiser sample in the denominator only.
fn kbd(n: usize, alpha: f64) -> Vec<f64> {
    let a = PI * alpha;
    let mut total = 0.0;
    let mut window = Vec::new();
    for i in 0..n {
        let t = i as f64 / n as f64;
        let z = a * a * t * (1.0 - t);
        let mut term = 1.0;
        let mut sum = 1.0;
        for k in 1..48 {
            term *= z / (k*k) as f64;
            sum += term;
            if term < sum * 1.0e-17 { break; }
        }
        total += sum;
        window.push(total);
    }
    for v in &mut window { *v = (*v / (total + 1.0)).sqrt(); }
    window
}

fn cis(angle: f64) -> (f64, f64) {
    (angle.cos(), angle.sin())
}

fn mul(a: (f64, f64), b: (f64, f64)) -> (f64, f64) {
    (a.0*b.0 - a.1*b.1, a.0*b.1 + a.1*b.0)
}

struct Plan {
    roots: Vec<(f64, f64)>,
    rotate: Vec<(f64, f64)>,
    reverse: Vec<usize>,
    sine: Vec<f64>,
    kaiser: Vec<f64>,
}

impl Plan {
    fn new(n: usize, alpha: f64) -> Plan {
        let mut sine = Vec::new();
        for i in 0..n {
            sine.push((PI * (i as f64 + 0.5) / (2*n) as f64).sin());
        }
        let mut roots = Vec::new();
        let mut rotate = Vec::new();
        let mut reverse = Vec::new();
        for i in 0..n/4 { roots.push(cis(4.0 * PI * i as f64 / n as f64)); }
        for i in 0..n/2 {
            rotate.push(cis(PI * (i as f64 + 0.125) / n as f64));
            let mut j = 0;
            let mut bit = 1;
            while bit < n/2 {
                j = 2*j + (i / bit) % 2;
                bit *= 2;
            }
            reverse.push(j);
        }
        Plan { roots, rotate, reverse, sine, kaiser: kbd(n, alpha) }
    }

    fn window(&self, shape: usize) -> &[f64] {
        if shape == 0 { &self.sine } else { &self.kaiser }
    }

    // DCT-IV via a positive-sign n/2-point FFT. A paired input (X[2j],
    // -X[n-1-2j]) contributes to the real even and imaginary reversed odd
    // outputs with phase pi*(4*j*k+j+k+1/4)/n. Fold by half a block for IMDCT.
    fn inverse(&self, input: &[f64], output: &mut [f64]) {
        let n = input.len();
        let half = n / 2;
        let mut work = [(0.0, 0.0); 512];
        for j in 0..half {
            work[self.reverse[j]] = mul((input[2*j], -input[n-1-2*j]), self.rotate[j]);
        }
        let mut width = 2;
        while width <= half {
            let mut base = 0;
            while base < half {
                for j in 0..width/2 {
                    let a = work[base+j];
                    let b = mul(work[base+j+width/2], self.roots[j*(half/width)]);
                    work[base+j] = (a.0+b.0, a.1+b.1);
                    work[base+j+width/2] = (a.0-b.0, a.1-b.1);
                }
                base += width;
            }
            width *= 2;
        }
        let mut dct = [0.0; 1024];
        let scale = 2.0 / n as f64;
        for j in 0..half {
            let (even, odd) = mul(work[j], self.rotate[j]);
            dct[2*j] = even * scale;
            dct[n-1-2*j] = odd * scale;
        }
        for i in 0..half {
            output[i] = dct[half+i];
            output[n-1-i] = -dct[half+i];
            output[n+i] = -dct[half-1-i];
            output[2*n-1-i] = -dct[half-1-i];
        }
    }
}

pub struct Synth {
    long: Plan,
    short: Plan,
    previous: usize,
    tail: [f64; 1024],
}

impl Synth {
    pub fn new() -> Synth {
        Synth { long: Plan::new(1024, 4.0), short: Plan::new(128, 6.0),
            previous: 0, tail: [0.0; 1024] }
    }

    pub fn reset(&mut self) {
        self.previous = 0;
        self.tail = [0.0; 1024];
    }

    pub fn run(&mut self, spectrum: &[f64], sequence: usize, shape: usize) -> Option<Vec<i32>> {
        if spectrum.len() != 1024 || sequence > 3 || shape > 1 { return None; }
        let mut signal = [0.0; 2048];
        if sequence == 2 {
            // Eight short windows occupy [448,1600); only the very first
            // rising edge uses the preceding frame's window shape.
            let mut block = [0.0; 256];
            let right = self.short.window(shape);
            for w in 0..8 {
                let left = self.short.window(if w == 0 { self.previous } else { shape });
                let start = 128*w;
                self.short.inverse(&spectrum[start..start+128], &mut block);
                for i in 0..128 {
                    signal[448+start+i] += block[i] * left[i];
                    signal[576+start+i] += block[128+i] * right[127-i];
                }
            }
        } else {
            self.long.inverse(spectrum, &mut signal);
            let left = self.long.window(self.previous);
            let right = self.long.window(shape);
            let start = self.short.window(shape);
            let stop = self.short.window(self.previous);
            for i in 0..1024 {
                // LONG_START tapers the right edge, LONG_STOP the left.
                if sequence != 3 { signal[i] *= left[i]; }
                else if i < 448 { signal[i] = 0.0; }
                else if i < 576 { signal[i] *= stop[i-448]; }
                if sequence != 1 { signal[2047-i] *= right[i]; }
                else if i < 448 { signal[2047-i] = 0.0; }
                else if i < 576 { signal[2047-i] *= start[i-448]; }
            }
        }
        let mut pcm = Vec::new();
        for i in 0..1024 {
            let value = (self.tail[i] + signal[i]) * 65536.0;
            if !value.is_finite() || !signal[1024+i].is_finite() { return None; }
            let sample = if value >= 2147483647.0 { i32::MAX }
                         else if value <= -2147483648.0 { i32::MIN }
                         else { value.round() as i32 };
            pcm.push(sample);
        }
        self.tail.copy_from_slice(&signal[1024..]);
        self.previous = shape;
        Some(pcm)
    }
}
