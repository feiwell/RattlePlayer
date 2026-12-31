# Verification map · 形式化验证进度

**0.12 ships with proof checking disabled.** The repository contains 22 local libraries with Rattle contracts, AnTT specifications and proof sources. This is a count of libraries, not a percentage of the decoder verified. The default build enables SIMD and whole-program optimization. Only use it with trusted local media.

| Scope | Evidence available | What is still open |
| --- | --- | --- |
| Individual functions | The rows below link to the precise claims and proof sources. The linked module notes record selected earlier checked builds and negative tests. | Repeat checks against the revision under review and record the exact target and dependencies. |
| Parser and decoder callers | [MP4 traversal](../src/isobmff.rs) and [cache allocation](../src/video.rs) use local contracts. | Show how caller invariants establish assumptions and carry guarantees through loops. |
| Parallel performance build | [Regression vectors](../tests/check.py) and [software comparisons](PERFORMANCE.md) exercise the implementation. | No current proof for the parallel paths. The manual target in [BUILD.bazel](../BUILD.bazel) has a different feature configuration. |
| End-to-end playback | Muted desktop checks cover selected files and operations. | There is no end-to-end proof of bitstream conformance, playback timing or desktop safety. |

## Read one guarantee

For a 3840 × 2160 Main 10 picture, [layout](../verified/frame_layout/src/lib.rt) counts 24,883,200 bytes. Two pictures fit in its 64 MiB reorder budget. Three do not. The contract bounds the product of the returned frame size and slot count. The decoder also holds reference pictures and transport buffers outside that budget.

The [frame layout notes](../verified/frame_layout/README.md) record a historical check that rejected a deliberately changed slot cap. [MP4 box](../verified/mp4_box/README.md) and [PCM gain](../verified/pcm_gain/README.md) have similar experiments. Those checks apply to the versions and properties described in each record.

## Library index

Each link opens the actual source for that column. The contracts define the scope. A proof file may be short when an automatic tactic handles the goals.

| Area | Function group | Contract | Specification | Proof source |
| --- | --- | --- | --- | --- |
| Container | Box extent, table size and pixel aspect | [mp4_box](../verified/mp4_box/src/lib.rt) | [Spec](../verified/mp4_box/specs/Lib.antt) | [Proof](../verified/mp4_box/proofs/Lib.antt) |
| Container | Numeric color metadata | [mp4_colr](../verified/mp4_colr/src/lib.rt) | [Spec](../verified/mp4_colr/specs/Lib.antt) | [Proof](../verified/mp4_colr/proofs/Lib.antt) |
| Container | EBML identifiers and element ends | [ebml_bounds](../verified/ebml_bounds/src/lib.rt) | [Spec](../verified/ebml_bounds/specs/Lib.antt) | [Proof](../verified/ebml_bounds/proofs/Lib.antt) |
| Container | Matroska display geometry | [mkv_geometry](../verified/mkv_geometry/src/lib.rt) | [Spec](../verified/mkv_geometry/specs/Lib.antt) | [Proof](../verified/mkv_geometry/proofs/Lib.antt) |
| Container | Track duration and sample bounds | [movie_bounds](../verified/movie_bounds/src/lib.rt) | [Spec](../verified/movie_bounds/specs/Lib.antt) | [Proof](../verified/movie_bounds/proofs/Lib.antt) |
| Container | RIFF chunks and PCM layout | [wave_layout](../verified/wave_layout/src/lib.rt) | [Spec](../verified/wave_layout/specs/Lib.antt) | [Proof](../verified/wave_layout/proofs/Lib.antt) |
| Video | Length-prefixed NAL units | [nal_span](../verified/nal_span/src/lib.rt) | [Spec](../verified/nal_span/specs/Lib.antt) | [Proof](../verified/nal_span/proofs/Lib.antt) |
| Video | HEVC slice rows | [slice_rows](../verified/slice_rows/src/lib.rt) | [Spec](../verified/slice_rows/specs/Lib.antt) | [Proof](../verified/slice_rows/proofs/Lib.antt) |
| Video | Picture order and reference arithmetic | [hevc_order](../verified/hevc_order/src/lib.rt) | [Spec](../verified/hevc_order/specs/Lib.antt) | [Proof](../verified/hevc_order/proofs/Lib.antt) |
| Video | Quantization parameter updates | [hevc_qp](../verified/hevc_qp/src/lib.rt) | [Spec](../verified/hevc_qp/specs/Lib.antt) | [Proof](../verified/hevc_qp/proofs/Lib.antt) |
| Video | HRD sublayers and entries | [hevc_hrd_bounds](../verified/hevc_hrd_bounds/src/lib.rt) | [Spec](../verified/hevc_hrd_bounds/specs/Lib.antt) | [Proof](../verified/hevc_hrd_bounds/proofs/Lib.antt) |
| Video | Picture bytes and reorder slots | [frame_layout](../verified/frame_layout/src/lib.rt) | [Spec](../verified/frame_layout/specs/Lib.antt) | [Proof](../verified/frame_layout/proofs/Lib.antt) |
| Video | Display aspect ratio | [display_ratio](../verified/display_ratio/src/lib.rt) | [Spec](../verified/display_ratio/specs/Lib.antt) | [Proof](../verified/display_ratio/proofs/Lib.antt) |
| Video | Range and color selection | [color_rules](../verified/color_rules/src/lib.rt) | [Spec](../verified/color_rules/specs/Lib.antt) | [Proof](../verified/color_rules/proofs/Lib.antt) |
| Audio | Sample windows and seeks | [audio_window](../verified/audio_window/src/lib.rt) | [Spec](../verified/audio_window/specs/Lib.antt) | [Proof](../verified/audio_window/proofs/Lib.antt) |
| Audio | 64-tap stereo convolution | [fir_dot](../verified/fir_dot/src/lib.rt) | [Spec](../verified/fir_dot/specs/Lib.antt) | [Proof](../verified/fir_dot/proofs/Lib.antt) |
| Audio | In-place mono expansion | [mono_pcm](../verified/mono_pcm/src/lib.rt) | [Spec](../verified/mono_pcm/specs/Lib.antt) | [Proof](../verified/mono_pcm/proofs/Lib.antt) |
| Audio | Integer gain and rounding | [pcm_gain](../verified/pcm_gain/src/lib.rt) | [Spec](../verified/pcm_gain/specs/Lib.antt) | [Proof](../verified/pcm_gain/proofs/Lib.antt) |
| Audio | PCM conversion to Q31 | [pcm_input](../verified/pcm_input/src/lib.rt) | [Spec](../verified/pcm_input/specs/Lib.antt) | [Proof](../verified/pcm_input/proofs/Lib.antt) |
| Audio | Accumulator conversion to S16 | [quantize](../verified/quantize/src/lib.rt) | [Spec](../verified/quantize/specs/Lib.antt) | [Proof](../verified/quantize/proofs/Lib.antt) |
| Control | Playback messages and targets | [control_packet](../verified/control_packet/src/lib.rt) | [Spec](../verified/control_packet/specs/Lib.antt) | [Proof](../verified/control_packet/proofs/Lib.antt) |
| Control | Cue ordering and search bounds | [cue_search](../verified/cue_search/src/lib.rt) | [Spec](../verified/cue_search/specs/Lib.antt) | [Proof](../verified/cue_search/proofs/Lib.antt) |

## Help close a gap

Start with [the MP4 caller exercise](https://github.com/feiwell/RattlePlayer/issues/2). A written argument or a counterexample is useful. For a machine-checked result, include the revision, toolchain, target, features, command, assumptions and remaining obligations. See [contribution guidance](../CONTRIBUTING.md).

**中文说明**　表中 22 个模块均有契约、规格与证明材料。历史检查只对应各模块记录中的版本和性质。0.12 默认关闭证明，新并行路径尚未证明。要判断某项结论能否用于播放器，还需核对调用者的前提、编译特性和依赖。参见[验证记录](PROJECT.md#验证记录)。
