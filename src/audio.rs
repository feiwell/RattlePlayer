use audio_window::{LEFT, OVERLAP, MAX_OUTPUT};

pub use wave_layout::supported_rate;

// Decode to signed Q31. Keep the low bits until the final conversion to S16LE.
pub struct Format {
    pub width: usize,
    pub stride: usize,
    pub float: bool,
}

impl Format {
    fn float_sample(b: &[u8], i: usize) -> Option<i32> {
        let v = f32::from_le_bytes([b[i], b[i+1], b[i+2], b[i+3]]);
        if !v.is_finite() { return None; }
        Some(if v >= 1.0 { i32::MAX } else if v <= -1.0 { i32::MIN }
             else { (v * 2147483648.0) as i32 })
    }

    pub fn decode(&self, raw: &[u8], frames: &mut [(i32, i32)]) -> bool {
        if !self.float { return pcm_input::decode(raw, self.width, self.stride, frames); }
        if self.width != 4 || (self.stride != 4 && self.stride != 8)
            || frames.len().checked_mul(self.stride) != Some(raw.len()) { return false; }
        let mut i = 0;
        for pair in frames {
            let left = match Self::float_sample(raw, i) {
                Some(v) => v,
                None => return false,
            };
            let mut right = left;
            if self.width != self.stride {
                right = match Self::float_sample(raw, i + self.width) {
                    Some(v) => v,
                    None => return false,
                };
            }
            *pair = (left, right);
            i += self.stride;
        }
        true
    }
}

const TAPS: usize = OVERLAP + 1;
const ONE: i64 = 1 << 24;

// One fractional delay, windowed about the exact source time. Normalize each
// quantized phase to unity DC gain, including the final rounding residual.
fn coefficients(frac: f64, cutoff: f64) -> [i32; TAPS] {
    let mut kernel = [0.0f64; TAPS];
    let mut sum = 0.0;
    for i in 0..TAPS {
        let x = i as f64 - LEFT as f64 - frac;
        let t = std::f64::consts::PI * x;
        let sinc = if t == 0.0 { cutoff } else { (t * cutoff).sin() / t };
        let window = 0.42 + 0.5 * (t / 32.0).cos() + 0.08 * (t / 16.0).cos();
        kernel[i] = sinc * window;
        sum += kernel[i];
    }
    let mut taps = [0i32; TAPS];
    let mut residual = ONE as i32;
    for i in 0..TAPS {
        taps[i] = (kernel[i] * ONE as f64 / sum).round() as i32;
        residual -= taps[i];
    }
    taps[LEFT] += residual;
    taps
}

pub struct Filter {
    pub quantum: usize,
    pub block: usize,
    phases: Vec<fir_dot::Kernel>,
}

impl Filter {
    pub fn new(rate: usize) -> Option<Filter> {
        if !supported_rate(rate) { return None; }
        let mut gcd = 48000;
        let mut b = rate;
        while b != 0 {
            let next = gcd % b;
            gcd = b;
            b = next;
        }
        let quantum = rate / gcd;
        let period = 48000 / gcd;
        let mut phases = Vec::new();
        if rate != 48000 {
            let cutoff = 0.92 * rate.min(48000) as f64 / rate as f64;
            for p in 0..period {
                let frac = (p * rate % 48000) as f64 / 48000.0;
                phases.push(fir_dot::Kernel::new(coefficients(frac, cutoff))?);
            }
        }
        // A block contains complete periods, at most 960 output frames.
        Some(Filter { quantum, block: (MAX_OUTPUT / period) * quantum, phases })
    }

    pub fn convert(&self, input: &[(i32, i32)], count: usize, rate: usize, out: &mut [u8]) -> usize {
        let frames = match audio_window::output_frames(count, rate) {
            Some(n) => n,
            None => return 0,
        };
        let extra = if rate == 48000 { 0 } else { OVERLAP };
        if out.len() < frames*4 || input.len() < count+extra
            || (rate != 48000 && self.phases.is_empty()) { return 0; }
        for j in 0..frames {
            let (l, r) = if rate == 48000 {
                (input[j].0 as i64 * ONE, input[j].1 as i64 * ONE)
            } else {
                let base = j * rate / 48000;
                match self.phases[j % self.phases.len()].dot(input, base) {
                    Some(sum) => sum,
                    None => return 0,
                }
            };
            let left = quantize::s16(l).to_le_bytes();
            let right = quantize::s16(r).to_le_bytes();
            out[j * 4] = left[0];
            out[j * 4 + 1] = left[1];
            out[j * 4 + 2] = right[0];
            out[j * 4 + 3] = right[1];
        }
        frames * 4
    }
}
