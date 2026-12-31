# CABAC 二进制算术引擎和数字表

`src/cabac.rs` 按 [ITU-T H.264](https://www.itu.int/rec/T-REC-H.264-202108-S/en) §9.3 实现 8 位 4:2:0 视频的上下文初始化、普通决策、旁路、终止和 I_PCM 后重启。普通决策以 64 个概率索引与 MPS 标志打包保存状态，区间重整时只读取所需的位。上下文 276 留给终止操作，不作为普通上下文使用。初始 9 位偏移值须小于 510；对齐填充不全为 1、输入耗尽或上下文越界时返回失败。此模块不负责宏块语法和重建。

## 标准数值及重建方式

`src/cabac_tables.rs` 中仅有 H.264 标准规定的数字，转录来源为 [Cisco OpenH264 固定提交 d6f1960cdd746f6dc2702d90a4162d483b932782 的 common_tables.cpp 第 374–882 行](https://github.com/cisco/openh264/blob/d6f1960cdd746f6dc2702d90a4162d483b932782/codec/common/src/common_tables.cpp#L374-L882)。原文件 SHA-256：`2cf0a5fc3fce813413566af2ced506eb91a1e0c3f625abc9ca9bf70e0ffef958`。仅转换 3 张表，不使用其编码器、解码器或任何控制流程。常规构建和播放均不联网、不运行生成器、不链接 OpenH264。

变更：原始上下文表按 I、P/B 初始化编号 0、1、2 重排为 4 组 × 460 对 `(m,n)`，`CTX_NA` 占位值置零，两个系数分别加 128 后合并为一个 u16。区间表按状态和区间扁平化。下一状态表改为每对先放 MPS、再放 LPS 的下一状态索引。

手动重建：将上述原文件以原字节放到 `build/bins-dev/common_tables.cpp`，在项目目录使用 PowerShell 7.4 以上运行：

```powershell
python scripts/cabac_tables.py build/bins-dev > build/bins-dev/candidate.rs
git diff --no-index --ignore-space-at-eol src/cabac_tables.rs build/bins-dev/candidate.rs
```

开发复核：使用 [Android libavc 固定提交 27d71709c3f1abc2ae798b025d45d457bd52bad3 的预计算状态表](https://github.com/ittiam-systems/libavc/blob/27d71709c3f1abc2ae798b025d45d457bd52bad3/common/ih264_cabac_tables.c#L53-L9270) 作为独立对照，不作为生成输入。排除不可用的 I 片上下文 11–59 和专用终止上下文 276，52 个 QP 下共 92,924 个初始态逐一相同，512 个区间及状态转换组合均一致。临时 Rust 驱动与使用独立表和多位预读的参考区间模型对照：471,862 次普通决策、102,412 次旁路、1,702 次终止操作的结果和累积耗位一致；另核对 512 个初始偏移、对齐、截断和 PCM 后重启。这些是模块级运行测试，不是解码器完整性的形式化证明。

## Cisco OpenH264 数值表上游许可

```text
Copyright (c)  2013, Cisco Systems
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:

   * Redistributions of source code must retain the above copyright
     notice, this list of conditions and the following disclaimer.

   * Redistributions in binary form must reproduce the above copyright
     notice, this list of conditions and the following disclaimer in
     the documentation and/or other materials provided with the
     distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS
FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE
COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT,
INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING,
BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT
LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN
ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
POSSIBILITY OF SUCH DAMAGE.
```
