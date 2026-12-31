# AAC-LC 数值表来源和复核

`src/aac_tables.rs` 是 RattlePlayer 的离线生成文件。采用 ISO/IEC 14496-3 AAC 的数值表；不在运行时加载、链接、下载或调用外部编解码器。

## 来源与变更

取自 Ittiam Systems [libxaac 固定提交 2fbadd57bca46693b7a077bcf1513131106d960c](https://github.com/ittiam-systems/libxaac/tree/2fbadd57bca46693b7a077bcf1513131106d960c) 的两个数字表区段：

- [encoder/ixheaace_rom.c，809–1126 行](https://github.com/ittiam-systems/libxaac/blob/2fbadd57bca46693b7a077bcf1513131106d960c/encoder/ixheaace_rom.c#L809-L1126)：比例因子及 11 个频谱 Huffman 码本的码长和码字。文件 SHA-256：`2263c22c19d4170268172bf3e619ec4d9c9376503cd96a0de285ffb3873bbd8b`。
- [decoder/ixheaacd_aac_rom.c，31–94 行](https://github.com/ittiam-systems/libxaac/blob/2fbadd57bca46693b7a077bcf1513131106d960c/decoder/ixheaacd_aac_rom.c#L31-L94)：1024 线长窗和 128 线短窗的比例因子带宽。文件 SHA-256：`db5a3e1dc91cf7f837637c6af91e3a8f1f756638b6b1a1716d59929767ee87cf`。

变更：仅提取上述数值，解包双码本的码长，检查重复、前缀冲突和完整性，重建 12 棵二叉前缀树，按窗口尺寸将带宽累加为边界。负叶子记录 `-1 - 序号`，非负边指向一对孩子。码本 0 的序号为 0–120，减去 60 得比例因子差值；码本 1–11 的序号按元组字典序排列。元组、符号位与逃逸位不在本模块内处理。采样率映射按 Hz 查找，并非对播放器接受格式的承诺。没有移植 libxaac 的解码或控制流程。

## 重建

正常编译不需要运行生成器。维护者可将上述两个原文件按原名、原字节放入同一目录，用 Python 3.10 以上生成候选文件。示例（项目根目录、PowerShell 7.4 以上）：

```powershell
python scripts/aac_tables.py build/aac-tables-dev > build/aac-tables-dev/candidate.rs
git diff --no-index --ignore-space-at-eol src/aac_tables.rs build/aac-tables-dev/candidate.rs
```

生成器校验两个输入的 SHA-256，不执行上游代码。开发时以 [Symphonia AAC 0.5.5](https://crates.io/crates/symphonia-codec-aac/0.5.5) 的码表和分带数值作独立对照（不作为生成输入）：1,362 个 `(码长, 码字)` 及 12 张频带边界表均一致。另以临时 Rust 驱动对实际 `src/bits.rs` 和 `src/aac_tables.rs` 测试每个码字的 8 种起始偏移、全部不完整前缀，合计 23,753 次；并检查 13 种采样率的两种窗长映射。这些是运行检查，不是算法正确性证明。

## 上游声明

Copyright (C) 2023 The Android Open Source Project (encoder table)

Copyright (C) 2018 The Android Open Source Project (decoder table)

Originally developed and contributed by Ittiam Systems Pvt. Ltd, Bangalore

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at:

http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.

见上游 [LICENSE](https://github.com/ittiam-systems/libxaac/blob/2fbadd57bca46693b7a077bcf1513131106d960c/LICENSE) 与 [NOTICE](https://github.com/ittiam-systems/libxaac/blob/2fbadd57bca46693b7a077bcf1513131106d960c/NOTICE)。Apache License 2.0 的完整文本在源码树 `.agents/upstream-rattle/LICENSE`、便携包 `licenses/Rattle/LICENSE` 中亦可查阅。本声明不替播放器其他部分指定许可。
