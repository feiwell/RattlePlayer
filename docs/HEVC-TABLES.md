# HEVC CABAC 数表和来源

`src/hevc_cabac.rs` 按 [ITU-T H.265](https://www.itu.int/rec/T-REC-H.265/en) 第 9.3 节实现 Main 子集的上下文初始化、普通二进制决策、旁路和终止。调用者传入已完成字节对齐的位流、`initType`（0 为 I、1 为 P、2 为 B，须先处理 `cabac_init_flag`）及 0–51 的片 QP。B 初始化表可供交换初始化使用，不表示支持所有 B 片语法。算术区间的 LPS 与状态转换表复用已有 [CABAC 数表](CABAC.md)，不使用 AVC 的初始化参数。

初始化值转录自 [HM 参考软件 ContextTables.h，提交 382e0a040c7f0189670c4aad9716d45db977b319，第 170–474 行](https://github.com/listenlink/HM/blob/382e0a040c7f0189670c4aad9716d45db977b319/source/Lib/TLibCommon/ContextTables.h#L170-L474)，原文件 SHA-256 为 `925bd8188116ee62d268f6ae8ec207a53c42764c877715a7bbb99a046fc91ff6`。仅提取标准规定的 `initValue` 数字，未引入外部编解码器的实现。按 I、P、B 重排，普通上下文取 `154` 为初值，再按语法元素覆盖；末个有效系数 X/Y 坐标共享初值但独立更新。亮度和色度的有效系数标志分别使用 27 和 15 个普通上下文，未启用范围扩展的附加语法。每个运行时状态按 `2*pStateIdx + valMPS` 存储。构建和播放均不需下载数表。

独立复核对照 [Ittiam libhevc 预计算状态表，提交 95f0d26533361b5c0802b4a1107a5d116df47d68](https://github.com/ittiam-systems/libhevc/blob/95f0d26533361b5c0802b4a1107a5d116df47d68/common/ihevc_cabac_tables.c#L57-L3837)，原文件 SHA-256 为 `54969d81cf9d0037fc32b03b021e6158f60669fba089da829e1bf30d49da2ecf`。此表仅作为临时测试数据，不作为生成输入，不随包分发。去除保留位、重复别名和 I 片未用的上下文后，在 52 档 QP 下逐一比对了 23,140 个初始状态、256 个 LPS 区间值和 256 个转换值，全部一致。独立 Rust 驱动开启溢出检查，使用保留 23 位前瞻的定点区间模型与上述参考数表，逐步核对 645,243 次普通决策、257,527 次旁路、14,075 次终止操作的结果和累计耗位，并检查初始偏移、截断、对齐和非法参数。这些是模块级运行测试，不是算法正确性的形式化证明。

WPP 同步由 `save` 保存自适应上下文，`restart_row` 从新行子流读取初始 9 位偏移、将区间恢复为 510，并应用快照，不继承前一行的区间或偏移。独立驱动另核对了 156 个初始类型和 QP 组合下的模型恢复及非法行起点、越界和截断拒绝；子流边界、保存时机与图像重建需另行集成验证。

## HM 初始化数表的上游许可

```text
The copyright in this software is being made available under the BSD
License, included below. This software may be subject to other third party
and contributor rights, including patent rights, and no such rights are
granted under this license.

Copyright (c) 2010-2015, ITU/ISO/IEC
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

 * Redistributions of source code must retain the above copyright notice,
   this list of conditions and the following disclaimer.
 * Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.
 * Neither the name of the ITU/ISO/IEC nor the names of its contributors may
   be used to endorse or promote products derived from this software without
   specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS
BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF
THE POSSIBILITY OF SUCH DAMAGE.
```
