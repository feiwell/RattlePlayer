// H.265 E.2.3–4. Consume scheduling metadata only. Presentation times
// continue to come from the container. No allocation depends on HRD values.
use crate::bits::Bits;

fn sublayer(b: &mut Bits<'_>, nal: bool, vcl: bool, sub_pic: bool) -> Option<()> {
    // fixed_pic_rate_general_flag implies fixed_pic_rate_within_cvs_flag.
    let fixed = b.bit()? || b.bit()?;
    let duration_minus1 = if fixed { b.ue()? } else { 0 };
    let low_delay = !fixed && b.bit()?;
    let cpb_minus1 = if low_delay { 0 } else { b.ue()? };
    let entries = hevc_hrd_bounds::entries(nal, vcl, duration_minus1, cpb_minus1)?;
    // NAL entries precede VCL entries. Both use the same sub-picture flag.
    for _ in 0..entries {
        b.ue()?; // bit_rate_value_minus1
        b.ue()?; // cpb_size_value_minus1
        if sub_pic {
            b.ue()?; // cpb_size_du_value_minus1
            b.ue()?; // bit_rate_du_value_minus1
        }
        b.bit()?; // cbr_flag
    }
    Some(())
}

// Both the SPS VUI and the first VPS record include common information.
// sublayers is the actual count, not max_sub_layers_minus1.
pub fn parameters(b: &mut Bits<'_>, sublayers: usize) -> Option<()> {
    let nal = b.bit()?;
    let vcl = b.bit()?;
    let mut sub_pic = false;
    if nal || vcl {
        sub_pic = b.bit()?;
        if sub_pic {
            b.take(8 + 5 + 1 + 5)?; // tick divisor, DU lengths and SEI flag
        }
        b.take(4 + 4)?; // bit_rate_scale, cpb_size_scale
        if sub_pic { b.take(4)?; } // cpb_size_du_scale
        b.take(5 + 5 + 5)?; // initial CPB, AU removal and DPB output lengths
    }
    let count = hevc_hrd_bounds::sublayers(sublayers, b.left())?;
    for _ in 0..count {
        sublayer(b, nal, vcl, sub_pic)?;
    }
    Some(())
}

// Called after VPS timing, with vps_num_layer_sets_minus1 already checked
// to be zero. Only layer set 0 exists, so no inherited common information.
pub fn vps(b: &mut Bits<'_>, sublayers: usize) -> Option<()> {
    let count = b.ue()?;
    if count == 0 { return Some(()); }
    if count != 1 || b.ue()? != 0 { return None; }
    parameters(b, sublayers)
}
