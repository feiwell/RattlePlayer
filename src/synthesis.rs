// MPEG-1 Layer III, one channel. Input order is subband-major. Short-block
// input is already reordered: xr[18 * band + 3 * frequency + window].
use std::f64::consts::PI;

// ISO/IEC 11172-3, Table 3-B.3. Signed Q16, including the central tap.
// Numerical reference and its license: docs/MP3-WINDOW.md.
const D: [i32; 257] = [
    0, -1, -1, -1, -1, -1, -1, -2, -2, -2, -2, -3, -3, -4, -4, -5,
    -5, -6, -7, -7, -8, -9, -10, -11, -13, -14, -16, -17, -19, -21, -24, -26,
    -29, -31, -35, -38, -41, -45, -49, -53, -58, -63, -68, -73, -79, -85, -91, -97,
    -104, -111, -117, -125, -132, -139, -147, -154, -161, -169, -176, -183, -190, -196, -202, -208,
    213, 218, 222, 225, 227, 228, 228, 227, 224, 221, 215, 208, 200, 189, 177, 163,
    146, 127, 106, 83, 57, 29, -2, -36, -72, -111, -153, -197, -244, -294, -347, -401,
    -459, -519, -581, -645, -711, -779, -848, -919, -991, -1064, -1137, -1210, -1283, -1356, -1428, -1498,
    -1567, -1634, -1698, -1759, -1817, -1870, -1919, -1962, -2001, -2032, -2057, -2075, -2085, -2087, -2080, -2063,
    2037, 2000, 1952, 1893, 1822, 1739, 1644, 1535, 1414, 1280, 1131, 970, 794, 605, 402, 185,
    -45, -288, -545, -814, -1095, -1388, -1692, -2006, -2330, -2663, -3004, -3351, -3705, -4063, -4425, -4788,
    -5153, -5517, -5879, -6237, -6589, -6935, -7271, -7597, -7910, -8209, -8491, -8755, -8998, -9219, -9416, -9585,
    -9727, -9838, -9916, -9959, -9966, -9935, -9863, -9750, -9592, -9389, -9139, -8840, -8492, -8092, -7640, -7134,
    6574, 5959, 5288, 4561, 3776, 2935, 2037, 1082, 70, -998, -2122, -3300, -4533, -5818, -7154, -8540,
    -9975, -11455, -12980, -14548, -16155, -17799, -19478, -21189, -22929, -24694, -26482, -28289, -30112, -31947, -33791, -35640,
    -37489, -39336, -41176, -43006, -44821, -46617, -48390, -50137, -51853, -53534, -55178, -56778, -58333, -59838, -61289, -62684,
    -64019, -65290, -66494, -67629, -68692, -69679, -70590, -71420, -72169, -72835, -73415, -73908, -74313, -74630, -74856, -74992,
    75038,
];

pub struct Synth {
    butterfly: [(f64, f64); 8],
    // Store the transform tables by input coefficient. Adjacent outputs
    // accumulate independently while retaining the original sum order.
    long: Vec<[f64; 36]>,
    short: Vec<[f64; 12]>,
    matrix: Vec<[f64; 32]>,
    // Window taps include the Q16-to-Q31 scaling.
    taps: Vec<[f64; 32]>,
    overlap: [f64; 576],
    history: Vec<[f64; 64]>,
    head: usize,
}

// Mode 0: long, 1: start, 3: stop. A stop is a reversed start.
fn long_window(mode: usize, i: usize) -> f64 {
    let t = if mode == 3 { 35 - i } else { i };
    if mode == 0 || t < 18 {
        ((t as f64 + 0.5) * PI / 36.0).sin()
    } else if t < 24 {
        1.0
    } else if t < 30 {
        ((t as f64 - 17.5) * PI / 12.0).sin()
    } else {
        0.0
    }
}

fn clip(q31: f64) -> i32 {
    if q31 >= 2147483647.0 { return i32::MAX; }
    if q31 <= -2147483648.0 { return i32::MIN; }
    q31.round() as i32
}

impl Synth {
    pub fn new() -> Synth {
        let ci = [-0.6f64, -0.535, -0.33, -0.185, -0.095, -0.041, -0.0142, -0.0037];
        let mut butterfly = [(0.0, 0.0); 8];
        for k in 0..8 {
            let c = 1.0 / (1.0 + ci[k] * ci[k]).sqrt();
            butterfly[k] = (c, c * ci[k]);
        }
        let mut long = Vec::with_capacity(54);
        for mode in [0usize, 1, 3] {
            let offset = long.len();
            long.resize(offset + 18, [0.0; 36]);
            for i in 0..36 {
                let w = long_window(mode, i);
                for k in 0..18 {
                    let phase = ((2 * i + 19) * (2 * k + 1)) as f64;
                    long[offset + k][i] = w * (phase * PI / 72.0).cos();
                }
            }
        }
        let mut short = Vec::new();
        short.resize(6, [0.0; 12]);
        for i in 0..12 {
            let w = ((i as f64 + 0.5) * PI / 12.0).sin();
            for k in 0..6 {
                let phase = ((2 * i + 7) * (2 * k + 1)) as f64;
                short[k][i] = w * (phase * PI / 24.0).cos();
            }
        }
        let mut matrix = Vec::with_capacity(32);
        for k in 0..32 {
            let mut row = [0.0; 32];
            for i in 0..32 {
                row[i] = ((i * (2 * k + 1)) as f64 * PI / 64.0).cos();
            }
            matrix.push(row);
        }
        let mut history = Vec::new();
        let mut taps = Vec::new();
        for age in 0..16 {
            history.push([0.0; 64]);
            let mut row = [0.0; 32];
            for n in 0..32 {
                let i = age * 32 + n;
                let mut tap = D[i.min(512 - i)];
                if i > 256 && i % 64 != 0 { tap = -tap; }
                row[n] = tap as f64 * 32768.0;
            }
            taps.push(row);
        }
        Synth { butterfly, long, short, matrix, taps, overlap: [0.0; 576], history, head: 0 }
    }

    // Carry only the IMDCT tail and the previous synthesis slots between calls.
    pub fn reset(&mut self) {
        self.overlap = [0.0; 576];
        for slot in &mut self.history { *slot = [0.0; 64]; }
        self.head = 0;
    }

    fn hybrid(&self, input: &[f64], mode: usize) -> [f64; 36] {
        let mut time = [0.0; 36];
        // A silent band still drains the previous granule's overlap below.
        if input.iter().all(|&v| v == 0.0) { return time; }
        if mode == 2 {
            for win in 0..3 {
                let mut block = [0.0; 12];
                for k in 0..6 {
                    let row = &self.short[k];
                    for i in 0..12 { block[i] += row[i] * input[3 * k + win]; }
                }
                for i in 0..12 { time[6 + 6 * win + i] += block[i]; }
            }
        } else {
            // Keep a contiguous accumulator separate from the overlap
            // destination so the inner loop can vectorize across time.
            let mut block = [0.0; 36];
            let offset = if mode == 3 { 36 } else if mode == 1 { 18 } else { 0 };
            for k in 0..18 {
                let x = input[k];
                let row = &self.long[offset + k];
                for i in 0..36 { block[i] += row[i] * x; }
            }
            time.copy_from_slice(&block);
        }
        time
    }

    fn polyphase(&mut self, bands: &[f64; 32], out: &mut [i32]) {
        // The standard's 64 matrix rows are DCT-II rows 16..79. Only 32
        // distinct rows are needed: X[32]=0, X[64-k]=X[64+k]=-X[k].
        let mut dct = [0.0; 32];
        for k in 0..32 {
            let x = bands[k];
            let row = &self.matrix[k];
            for i in 0..32 { dct[i] += row[i] * x; }
        }
        self.head = (self.head + 15) % 16;
        let v = &mut self.history[self.head];
        v[..16].copy_from_slice(&dct[16..]);
        v[16] = 0.0;
        for i in 17..48 { v[i] = -dct[48 - i]; }
        for i in 48..64 { v[i] = -dct[i - 48]; }

        // Gather the selected half of each 64-wide slot directly (no U or W
        // arrays): even ages use the first half and odd ages the second.
        let mut sums = [0.0; 32];
        for age in 0..16 {
            let slot = &self.history[(self.head + age) % 16];
            let taps = &self.taps[age];
            let start = (age % 2) * 32;
            for n in 0..32 { sums[n] += slot[start + n] * taps[n]; }
        }
        for n in 0..32 { out[n] = clip(sums[n]); }
    }

    pub fn granule(&mut self, xr: &mut [f64; 576], block_type: usize, mixed: bool, out: &mut [i32; 576]) {
        let long_bands = if block_type != 2 { 32 } else if mixed { 2 } else { 0 };
        for b in 1..long_bands {
            for k in 0..8 {
                let (c, a) = self.butterfly[k];
                let lo = 18 * b - 1 - k;
                let hi = 18 * b + k;
                let x = xr[lo];
                let y = xr[hi];
                xr[lo] = x * c - y * a;
                xr[hi] = y * c + x * a;
            }
        }
        let mut slots = [[0.0; 32]; 18];
        for b in 0..32 {
            let pos = 18 * b;
            let mode = if block_type == 2 && b < long_bands { 0 } else { block_type };
            let time = self.hybrid(&xr[pos..pos + 18], mode);
            for i in 0..18 {
                let x = time[i] + self.overlap[pos + i];
                self.overlap[pos + i] = time[i + 18];
                slots[i][b] = if (b & i & 1) != 0 { -x } else { x };
            }
        }
        for i in 0..18 { self.polyphase(&slots[i], &mut out[32 * i..32 * i + 32]); }
    }
}
