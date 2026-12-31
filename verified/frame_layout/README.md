# 画面载荷与显示缓存

`//verified/frame_layout:frame_layout` 提供 `frame_layout::layout(width, height, codec, reordered)`。调用方可传入 `!m.order.is_empty()` 作为第四个参数。

宽、高必须为正偶数，且分别不超过 4096、2160。仅接受下表中的编码。任一条件不满足时返回 `None`，其余情况返回 `Some((bytes, slots))`。

| 编码 | 紧密排列的画面 | 每帧字节数 |
| --- | --- | --- |
| 5、6 | 8 位 I420 | `width * height * 3 / 2` |
| 7 | 每样本占 2 字节的 yuv420p10le | `width * height * 3` |

无重排时固定 1 个槽。有重排时取 `min(18, 67108864 / bytes)`，整除向下取整。最大帧为 26,542,080 字节，64 MiB 足以容纳，因此无需再用 `.max(1)` 兜底。

## 证明范围

[实现](src/lib.rt) 采用普通 Rattle 的 `#[total]`，无前置条件。默认构建由 [AnTT 自动证明](proofs/Lib.antt) 检查终止、无 panic、运算不溢出及除数非零。`exact` 对所有输入规定与[数学定义](specs/Lib.antt)相同的返回值，覆盖接受与拒绝两个方向。`bounds` 对每个成功结果保证 `bytes > 0`、`1 ≤ slots ≤ 18`、`bytes * slots ≤ 67108864`。

64 MiB 仅约束每槽一帧的有效载荷之和。分配器开销、容器预留空间、解码参考帧、桌面预取、缓存读写和重排时序均在本库的证明范围之外。

## 本机独立复测

2026-12-31 在项目根目录用临时脚本执行以下命令。脚本位于本机 `build/frame-layout-lab/`，不属于库依赖。

```powershell
wsl -d Ubuntu -e bash build/frame-layout-lab/check.sh
& .\build\frame-layout-lab\host.ps1
wsl -d Ubuntu -e bash build/frame-layout-lab/run.sh
```

默认 Bazel 库构建通过。Windows Rust 同源实现与 WSL Rattle 测试程序各通过 88,661,382 次对照。宽 0 至 4098、高 0 至 2162、编码 4 至 8 和两种重排状态取全部组合，另测 12 组接近或等于 `usize::MAX` 的参数。参考程序逐平面计数并逐槽检查剩余预算。

在临时副本中将 I420 除数改为 3、槽数上限改为 17、编码 6 改为 4，三次构建均在 `exact` 失败。将乘法提前到输入检查前，两次乘法的溢出证明均失败。还原后逐文件比对一致，副本和正式库再次构建通过。
