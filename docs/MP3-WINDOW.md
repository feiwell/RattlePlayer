# MPEG-1 Layer III：合成窗与变换

`src/synthesis.rs` 是本项目的单声道合成模块，每声道独立保留一份历史。按 ISO/IEC 11172-3 §2.4.3.4.10 和合成滤波器组的公式实现：频域消混叠、加窗 IMDCT、重叠相加、奇数子带的奇数时间槽反相、32 子带多相合成。没有引入第三方解码器作为运行依赖。

- 输入为重排及反量化后的 576 个频谱值。长块按子带连续排列，短块地址为 `18*sb + 3*line + win`。MPEG-1 混合块的前两个子带是普通长块。消混叠使用表 3-B.9 的八个旋转常数，只在相邻长子带之间计算。
- 每声道输出为按时间排列的 576 个有符号 Q31 样本。一个连续声道共享同一个 `Synth`；开始新流时 `reset()`，不要在每次读取新帧时清空。随机定位时仍需由上层预解码，重建比特储存和合成历史。
- 合成窗 `D[0..=256]` 取自 ISO/IEC 11172-3:1993 表 3-B.3 的 [Q16 数值转录（filmcraft-mpa 0.9.0, lines 26–58）](https://docs.rs/filmcraft-mpa/0.9.0/src/filmcraft_mpa/tables.rs.html#26-58)。仅引用标准数值，初始化、变换、历史轮转及累加为本项目实现。后半段按原型滤波器的镜像对称及每 64 点换号恢复：`i > 256` 时除 64 的倍数外反转 `D[512-i]` 的符号。每个系数乘以 `32768`，同时完成 `2^-16` 和 Q31 的 `2^31` 缩放。
- 独立核对：用 48 kHz 单声道、128 kb/s 的合成帧，跨 8 个粒度依次检查普通长块、起始、短块、混合、停止、长块和两段零输入拖尾。用 `rustc` 运行本模块，输入直接给定的前 36 个频谱值（表 1 的 ±1 对、`global_gain=190`、零比例因子）；用本地 libmpg123 读取表达同样值的人工帧作对照。4,608 个样本对应，Q31 除以 65,536 后与其 S16 输出的最大绝对误差为 0.50036 个 S16 单位以内。该测试不包含上层 Rattle 比特流解析或完整播放器，也不是证明。

## 数值转录来源的许可

[filmcraft-mpa 0.9.0](https://crates.io/crates/filmcraft-mpa/versions) 提供 MIT OR Apache-2.0 双许可。这里为数值转录附上其 [MIT 许可原文](https://github.com/storytold/filmcraft/blob/main/LICENSE-MIT)，不替播放器其他部分指定许可。

```text
MIT License

Copyright (c) 2026 ArtCraft Team and the FilmCraft contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
