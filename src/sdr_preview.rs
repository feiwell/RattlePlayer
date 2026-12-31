// Optional SDR preview for large Main 10 pictures. The raw frame and DPB
// retain every sample. Each RGB8 scanline is R[width], G[width], B[width],
// directly consumable by Pillow's RGB;L decoder. As in desktop/color.py,
// expand nearest chroma, apply the matrix in f32 and round only at the end.
use crate::wave;
#[cfg(feature = "simd")]
use std::simd::prelude::*;

// Avoid the backend's scalar per-lane casts. At 2^23 adjacent binary32
// numbers differ by one, so shifting the center out is exact for every
// input sample. Color coefficients and rounding match the scalar tail.
#[cfg(feature = "simd")]
#[inline(always)]
fn unpack(s: &[u8], center: f32) -> f32x8 {
    use std::simd::ToBytes;
    let bits = u16x8::from_le_bytes(u8x16::from_slice(s)).cast::<u32>()
             + u32x8::splat(8388608.0f32.to_bits());
    let a = bits.to_array();
    let v = f32x8::from_array([
        f32::from_bits(a[0]),f32::from_bits(a[1]),f32::from_bits(a[2]),f32::from_bits(a[3]),
        f32::from_bits(a[4]),f32::from_bits(a[5]),f32::from_bits(a[6]),f32::from_bits(a[7]),
    ]);
    v-f32x8::splat(8388608.0+center)
}

#[cfg(feature = "simd")]
#[inline(always)]
fn quantize(x: f32x8) -> u32x8 {
    let a = (x*f32x8::splat(255.0)+f32x8::splat(0.5)).to_array();
    // The source is finite. Negative floats have the sign bit set, and
    // positive floats are ordered by their exponent and significand.
    let signed = i32x8::from_array([
        a[0].to_bits() as i32,a[1].to_bits() as i32,a[2].to_bits() as i32,a[3].to_bits() as i32,
        a[4].to_bits() as i32,a[5].to_bits() as i32,a[6].to_bits() as i32,a[7].to_bits() as i32,
    ]);
    let bits = signed.simd_max(i32x8::splat(0.5f32.to_bits() as i32))
                     .simd_min(i32x8::splat(255.5f32.to_bits() as i32)).cast::<u32>();
    // Truncate the positive 24-bit significand. The exponent of a value
    // in [0.5,255.5] gives a shift of 16 through 24 bits.
    let mantissa = (bits & u32x8::splat(0x7fffff)) | u32x8::splat(1<<23);
    let shift = u32x8::splat(127+23)-(bits >> u32x8::splat(23));
    mantissa >> shift
}

// Extract both groups in one shuffle. Converting each group to a short
// byte vector separately would spill all eight lanes through scalar code.
#[cfg(feature = "simd")]
#[inline(always)]
fn pair(a: f32x8, b: f32x8) -> u8x16 {
    use std::simd::{ToBytes,simd_swizzle};
    simd_swizzle!(quantize(a).to_le_bytes(),quantize(b).to_le_bytes(),
                  [0,4,8,12,16,20,24,28,32,36,40,44,48,52,56,60])
}

pub(super) struct Matrix {
    black: f32,
    scale: f32,
    blue: f32,
    red: f32,
    gu: f32,
    gv: f32,
}

impl Matrix {
    pub(super) fn new(tags: [u8;4]) -> Option<Matrix> {
        if tags[0] > 1 || tags[1] == 9 || tags[2] == 16 || tags[2] == 18 { return None; }
        let (kr,kb) = match tags[3] {
            1 => (0.2126f64,0.0722f64),
            9 => (0.2627,0.0593),
            _ => (0.299,0.114),
        };
        let kg = 1.0-kr-kb;
        let (black,ys,cs) = if tags[0] == 1 { (0.0f32,1023.0f64,1023.0f64) }
                            else { (64.0,876.0,896.0) };
        Some(Matrix { black, scale: (1.0/ys) as f32, blue: (2.0*(1.0-kb)/cs) as f32,
                      red: (2.0*(1.0-kr)/cs) as f32, gu: (-kb/kg) as f32, gv: (-kr/kg) as f32 })
    }

    #[cfg(feature = "simd")]
    #[inline(always)]
    fn vectors(&self, dst: &mut [u8], y: &[u8], u: &[u8], v: &[u8], width: usize) -> usize {
        let mut i = 0;
        while i+16 <= width {
            let b = unpack(&u[i..],512.0)*f32x8::splat(self.blue);
            let r = unpack(&v[i..],512.0)*f32x8::splat(self.red);
            let g = b*f32x8::splat(self.gu)+r*f32x8::splat(self.gv);
            let (r0,r1) = r.interleave(r);
            let (g0,g1) = g.interleave(g);
            let (b0,b1) = b.interleave(b);
            for row in 0..2 {
                let at = row*width+i;
                let line = row*3*width+i;
                let a = unpack(&y[2*at..],self.black)*f32x8::splat(self.scale);
                let b = unpack(&y[2*at+16..],self.black)*f32x8::splat(self.scale);
                pair(a+r0,b+r1).copy_to_slice(&mut dst[line..]);
                pair(a+g0,b+g1).copy_to_slice(&mut dst[line+width..]);
                pair(a+b0,b+b1).copy_to_slice(&mut dst[line+2*width..]);
            }
            i += 16;
        }
        i
    }

    fn rows(&self, dst: &mut [u8], y: &[u8], u: &[u8], v: &[u8], width: usize) {
        #[cfg(feature = "simd")]
        let mut i = self.vectors(dst,y,u,v,width);
        #[cfg(not(feature = "simd"))]
        let mut i = 0;
        while i < width {
            let b = (u16::from_le_bytes([u[i],u[i+1]]) as f32-512.0)*self.blue;
            let r = (u16::from_le_bytes([v[i],v[i+1]]) as f32-512.0)*self.red;
            let g = b*self.gu+r*self.gv;
            for j in 0..2 {
                for k in 0..2 {
                    let at = (j*width+i+k)*2;
                    let l = (u16::from_le_bytes([y[at],y[at+1]]) as f32-self.black)*self.scale;
                    let pos = j*3*width+i+k;
                    dst[pos] = ((l+r)*255.0+0.5) as u8;
                    dst[pos+width] = ((l+g)*255.0+0.5) as u8;
                    dst[pos+2*width] = ((l+b)*255.0+0.5) as u8;
                }
            }
            i += 2;
        }
    }

    pub(super) fn send(&self, data: &[u8], width: usize, height: usize) -> Option<()> {
        let n = width*height;
        if data.len() != n*3 || width > 4096 || (width|height)&1 != 0 { return None; }
        let mut buf = [0u8;4096*3*4];
        let mut row = 0;
        while row < height {
            let lines = (height-row).min(4);
            for j in 0..lines/2 {
                let at = (row/2+j)*width;
                self.rows(&mut buf[j*width*6..],&data[4*at..],&data[2*n+at..],
                          &data[2*n+n/2+at..],width);
            }
            if !wave::emit(&buf[..lines*width*3]) { return None; }
            row += lines;
        }
        Some(())
    }
}
