// HEVC §8.4.4: intra prediction for 8/10-bit 4:2:0. Coordinates and stride
// belong to one plane. The readiness map covers 4x4 units in luma space.

fn available(ready: &[bool], cols: usize, x: usize, y: usize, shift: usize) -> bool {
    ready[(y >> shift)*cols + (x >> shift)]
}

// Lay the two reference edges end to end: bottom-left to corner, then
// corner to top-right. Substitution moves in this order, *before* filtering.
fn references(plane: &[u16], stride: usize, x: usize, y: usize, n: usize,
              luma: bool, ready: &[bool], cols: usize, depth: usize) -> [i32;129] {
    let mut p = [-1i32;129];
    let shift = if luma { 2 } else { 1 };
    let mid = 2*n;
    let height = plane.len()/stride;
    if x > 0 && y > 0 && available(ready, cols, x-1, y-1, shift) {
        p[mid] = plane[(y-1)*stride+x-1] as i32;
    }
    if x > 0 {
        for i in 0..mid.min(height-y) {
            if available(ready, cols, x-1, y+i, shift) {
                p[mid-1-i] = plane[(y+i)*stride+x-1] as i32;
            }
        }
    }
    if y > 0 {
        for i in 0..mid.min(stride-x) {
            if available(ready, cols, x+i, y-1, shift) {
                p[mid+1+i] = plane[(y-1)*stride+x+i] as i32;
            }
        }
    }
    let mut prev = 1i32 << (depth-1);
    for &sample in &p[..4*n+1] {
        if sample >= 0 { prev = sample; break; }
    }
    for sample in &mut p[..4*n+1] {
        if *sample < 0 { *sample = prev; } else { prev = *sample; }
    }
    p
}

fn smooth(p: &mut [i32;129], n: usize, mode: usize, strong: bool, depth: usize) {
    if n == 4 || mode == 1 { return; }
    let distance = (mode as i32-10).abs().min((mode as i32-26).abs());
    let threshold = if n == 8 { 7 } else if n == 16 { 1 } else { 0 };
    if distance <= threshold { return; }
    // Strong smoothing has independent endpoints on the two edges and a
    // shared, unmodified corner. Both second-difference tests must pass.
    let limit = 1i32 << (depth-5);
    if strong && n == 32 && (p[0]+p[64]-2*p[32]).abs() < limit
        && (p[64]+p[128]-2*p[96]).abs() < limit {
        for i in 1..64 {
            let w = i as i32;
            p[i] = ((64-w)*p[0]+w*p[64]+32) >> 6;
            p[64+i] = ((64-w)*p[64]+w*p[128]+32) >> 6;
        }
    } else {
        let mut prev = p[0];
        for i in 1..4*n {
            let sample = p[i];
            p[i] = (prev+2*sample+p[i+1]+2) >> 2;
            prev = sample;
        }
    }
}

pub fn predict(pixels: &mut [u16], stride: usize, x: usize, y: usize, log2: usize,
               mode: usize, luma: bool, strong: bool, ready: &[bool], cols: usize,
               depth: usize) -> Option<()> {
    if depth != 8 && depth != 10 { return None; }
    if log2 < 2 || log2 > 5 || mode > 34 || stride == 0 || stride > 4096 { return None; }
    let n = 1usize << log2;
    let height = pixels.len()/stride;
    let unit = if luma { 4 } else { 2 };
    if pixels.len()%stride != 0 || stride%unit != 0 || height%unit != 0
        || cols != stride/unit || ready.len() < cols*(height/unit)
        || n > stride || n > height || x > stride-n || y > height-n { return None; }
    let mut p = references(pixels, stride, x, y, n, luma, ready, cols, depth);
    if luma { smooth(&mut p, n, mode, strong, depth); }
    let start = y*stride+x;
    let mid = 2*n;
    let size = n as i32;
    if mode == 0 {
        let right = p[mid+1+n];
        let bottom = p[mid-1-n];
        for j in 0..n {
            let left = p[mid-1-j];
            let row = start+j*stride;
            for i in 0..n {
                let top = p[mid+1+i];
                let h = size*left+(i as i32+1)*(right-left);
                let v = size*top+(j as i32+1)*(bottom-top);
                pixels[row+i] = ((h+v+size) >> (log2+1)) as u16;
            }
        }
    } else if mode == 1 {
        let mut total = size;
        for i in 0..n { total += p[mid-1-i]+p[mid+1+i]; }
        let dc = total >> (log2+1);
        for j in 0..n {
            let row = start+j*stride;
            for dst in &mut pixels[row..row+n] { *dst = dc as u16; }
        }
        if luma && n < 32 {
            pixels[start] = ((p[mid-1]+2*dc+p[mid+1]+2) >> 2) as u16;
            for i in 1..n {
                pixels[start+i] = ((p[mid+1+i]+3*dc+2) >> 2) as u16;
                pixels[start+i*stride] = ((p[mid-1-i]+3*dc+2) >> 2) as u16;
            }
        }
    } else {
        // Work in vertical coordinates, writing columns for horizontal modes.
        // Main sample 0 (the corner) lives at index n, leaving n slots for
        // negative projections. Positive projections use at most 2*n samples.
        let vertical = mode >= 18;
        let direction = if vertical { mode as i32-26 } else { 10-mode as i32 };
        let index = direction.abs() as usize;
        let magnitude = [0i32,2,5,9,13,17,21,26,32][index];
        let angle = if direction < 0 { -magnitude } else { magnitude };
        let mut main = [0i32;97];
        for i in 0..mid+1 { main[n+i] = if vertical { p[mid+i] } else { p[mid-i] }; }
        if angle < 0 {
            let inv = [0usize,4096,1638,910,630,482,390,315,256][index];
            let count = (-(size*angle >> 5)) as usize;
            for i in 1..count {
                let d = (128+i*inv) >> 8;
                main[n-i] = if vertical { p[mid-d] } else { p[mid+d] };
            }
        }
        let (across, along) = if vertical { (1, stride) } else { (stride, 1) };
        for j in 0..n {
            let delta = (j as i32+1)*angle;
            let base = (size+1+(delta >> 5)) as usize;
            let fraction = delta & 31;
            let row = start+j*along;
            for i in 0..n {
                let a = main[base+i];
                let v = if fraction == 0 { a } else {
                    a + ((fraction*(main[base+i+1]-a)+16) >> 5)
                };
                pixels[row+i*across] = v as u16;
            }
            if luma && n < 32 && angle == 0 {
                let side = if vertical { p[mid-1-j] } else { p[mid+1+j] };
                pixels[row] = (main[n+1]+((side-p[mid]) >> 1)).max(0).min((1<<depth)-1) as u16;
            }
        }
    }
    Some(())
}
