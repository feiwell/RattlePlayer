#![cfg_attr(feature = "simd", feature(portable_simd))]
// Test-only Windows/Linux I/O adapter. Force short reads and writes.
use std::io::{Read, Write};

#[cfg(test)]
mod bit_proof;
#[cfg(test)]
mod control_proof;
#[cfg(test)]
mod core_proof;
#[cfg(test)]
mod cue_proof;
#[cfg(test)]
mod fir_proof;
#[cfg(test)]
mod frame_cache_test;
#[cfg(test)]
mod hevc_order_proof;
#[cfg(test)]
mod hevc_qp_proof;
#[cfg(test)]
mod movie_proof;
#[cfg(test)]
mod pcm_input_proof;
#[cfg(test)]
mod ratio_proof;
#[cfg(test)]
mod slice_rows_proof;
#[cfg(test)]
mod wave_proof;

mod wave {
    include!("../src/wave.rs");
    #[test]
    fn overlapping_mono_expansion() {
        for n in 0..=130 {
            let mut buf: Vec<_> = (0..259).map(|i| (i*79) as u8).collect();
            let mut expected = buf.clone();
            let fits = n%2 == 0 && 2*n <= buf.len();
            if fits {
                for i in 0..n/2 {
                    expected[4*i..4*i+2].copy_from_slice(&buf[2*i..2*i+2]);
                    expected[4*i+2..4*i+4].copy_from_slice(&buf[2*i..2*i+2]);
                }
            }
            assert_eq!(duplicate_mono(&mut buf,n), fits);
            assert_eq!(buf, expected);
        }
    }
}
#[path = "../src/control.rs"]
mod control;
#[path = "../src/audio.rs"]
mod audio;
mod flac {
    include!("../src/flac.rs");
    #[cfg(test)]
    mod tests { include!("flac_rice_test.rs"); }
}
#[path = "../src/mp3.rs"]
mod mp3;
#[path = "../src/mp3_tables.rs"]
mod mp3_tables;
#[path = "../src/layer3.rs"]
mod layer3;
#[path = "../src/synthesis.rs"]
mod synthesis;
#[path = "../src/video.rs"]
mod video;
#[path = "../src/frame_cache.rs"]
mod frame_cache;
mod sdr_preview {
    include!("../src/sdr_preview.rs");
    #[cfg(test)]
    mod tests { include!("sdr_preview_test.rs"); }
}
mod video_color {
    include!(concat!(env!("RATTLEPLAYER_MODULES"), "/video_color.rs"));
}
#[path = "../src/avi.rs"]
mod avi;
#[path = "../src/isobmff.rs"]
mod isobmff;
#[path = "../src/ebml.rs"]
mod ebml;
#[path = "../src/mkv.rs"]
mod mkv;
#[path = "../src/ac3.rs"]
mod ac3;
#[path = "../src/ac3_alloc.rs"]
mod ac3_alloc;
#[path = "../src/ac3_synth.rs"]
mod ac3_synth;
// rust_host.py exports the executable body of the actual Rattle module.
mod bits {
    include!(concat!(env!("RATTLEPLAYER_MODULES"), "/bits.rs"));
}
mod avc {
    include!("../src/avc.rs");
    #[cfg(test)]
    mod tests { include!("avc_slices_test.rs"); }
}
#[path = "../src/hevc.rs"]
mod hevc;
#[path = "../src/hevc_hrd.rs"]
mod hevc_hrd;
#[path = "../src/hevc_params.rs"]
mod hevc_params;
#[path = "../src/hevc_cabac.rs"]
mod hevc_cabac;
mod hevc_coeff {
    include!("../src/hevc_coeff.rs");
    #[test]
    fn scan_roundtrip() {
        for width in [1, 2, 4, 8] {
            for dir in 0..=2 {
                for i in 0..width*width {
                    let pos = scan(i, width, dir);
                    assert_eq!(scan_index(pos%width, pos/width, width, dir), i);
                }
            }
        }
    }
}
mod hevc_transform {
    include!("../src/hevc_transform.rs");
    #[cfg(test)]
    mod tests { include!("hevc_transform_test.rs"); }
}
#[path = "../src/hevc_intra.rs"]
mod hevc_intra;
#[path = "../src/hevc_inter.rs"]
mod hevc_inter;
mod hevc_dpb {
    include!("../src/hevc_dpb.rs");
    #[cfg(test)]
    pub fn filter_refs() -> Refs {
        Refs {
            poc: 7, lists: [vec![0,1],vec![1,0]], pocs: [vec![-1,9],vec![9,-1]],
            keep: [false;16], retain: false, update_tid0: false,
        }
    }
}
#[path = "../src/hevc_mv.rs"]
mod hevc_mv;
mod hevc_mc {
    include!("../src/hevc_mc.rs");
    #[cfg(test)]
    mod tests { include!("hevc_mc_test.rs"); }
}
mod hevc_filter {
    include!("../src/hevc_filter.rs");
    #[cfg(test)]
    mod tests { include!("hevc_sao_test.rs"); }
}
#[path = "../src/cavlc.rs"]
mod cavlc;
#[path = "../src/intra.rs"]
mod intra;
mod inter {
    include!("../src/inter.rs");
    #[cfg(test)]
    mod tests { include!("avc_motion_test.rs"); }
}
mod deblock {
    include!("../src/deblock.rs");
    #[cfg(test)]
    mod tests { include!("avc_deblock_test.rs"); }
}
#[path = "../src/cabac.rs"]
mod cabac;
#[path = "../src/cabac_tables.rs"]
mod cabac_tables;
#[path = "../src/syntax.rs"]
mod syntax;
#[path = "../src/high.rs"]
mod high;
mod dpb {
    include!("../src/dpb.rs");
    #[cfg(test)]
    mod tests { include!("avc_blend_test.rs"); }
}
#[path = "../src/aac.rs"]
mod aac;
#[path = "../src/aac_tables.rs"]
mod aac_tables;
#[path = "../src/aac_synth.rs"]
mod aac_synth;

fn read(buf: &mut [u8]) -> usize {
    // The production Rattle core uses unbuffered writes. The Rust adapter
    // must also deliver the previous binary reply before blocking for a new
    // frame request, even when its final bytes contain no newline.
    if std::io::stdout().flush().is_err() { return 0; }
    let n = buf.len().min(137);
    std::io::stdin().read(&mut buf[..n]).unwrap_or(0)
}

fn write(buf: &[u8]) -> usize {
    let n = buf.len().min(113);
    std::io::stdout().write(&buf[..n]).unwrap_or(0)
}

fn main() {
    if !wave::run() {
        std::process::exit(1);
    }
}
