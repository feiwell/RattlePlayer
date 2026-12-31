# 单声道 PCM16LE 原地展开

根包可依赖 `//verified/mono_pcm:mono_pcm`。在读满单声道数据后，将完整的可写输出缓冲区和本次实际读入的字节数交给 `mono_pcm::expand(buf, bytes)`。只有返回 `true` 时，前 `2 * bytes` 个字节才是可交付的双声道 PCM。空输入成功，缓冲区保持原样。

## 契约与证明

`src/lib.rt` 使用普通 Rattle 方言，目标为 x86_64 Linux。`expand` 无前置条件，`#[total]` 要求终止且不发生 panic。所有下标和算术均已通过证明检查。容量判断使用 `bytes > buf.len() / 2`，避免直接倍增不受限的输入。

- 当且仅当 `bytes` 为偶数且其数学值的两倍不超过切片长度时返回 `true`。失败时整个切片与调用前相等。
- 成功时，对每个 `0 ≤ f < bytes / 2`，输出从偏移 `4 * f` 开始的四个字节依次等于原切片从 `2 * f` 开始的低字节、高字节、同一低字节、同一高字节。`specs/Lib.antt` 的 `frame` 直接比较调用前后的字节。
- 切片长度保持不变。所有偏移大于等于 `2 * bytes` 的字节保持原样。

`proofs/Invariants.antt` 以剩余帧数 `i` 为递减量。每轮开始时，前 `2 * i` 个字节仍是原输入，编号从 `i` 起的输出帧已经正确，输出区之后仍为原数据。每次先将 `i` 减一，再读出两个字节并写入两份。写入起点 `4 * i` 不早于剩余输入的终点 `2 * i`。证明使用核心库的自动策略及同一下标、其他下标两条写入引理。

## 独立验证

在项目根目录使用本机临时脚本 `wsl -d Ubuntu -e bash build/mono-pcm-lab/check.sh`，以 `--package_path="/mnt/d/RattlePlayer:%workspace%"` 构建 `//verified/mono_pcm:mono_pcm`。默认证明开启，无新增公理。以下检查仅覆盖此库及临时调用程序。

- 六个独立负测均被 Rattle 拒绝。将右声道高字节写成低字节破坏循环不变量，容量比较改为大于等于破坏成功判定，失败时篡改首字节和成功时篡改尾部各违反对应保持契约。末次写入偏移改成 4 未通过下标检查，先将输入字节数乘二未通过防溢出检查。恢复副本后重新构建通过，五个构建输入与正式库逐文件一致，正式库复测通过。
- `python -B build/mono-pcm-lab/host.py` 调用 `tests/rust_host.py` 的 `project`，以 Rust 2021、开启溢出检查编译。Windows Rust 通过 78,664 例，包含所有 65,536 个单帧样本、空输入、奇数字节数、接近 `usize::MAX` 的输入、1 到 960 帧的容量边界和尾部逐字节比对。
- `wsl -d Ubuntu -e bash build/mono-pcm-lab/smoke.sh` 在临时根包中依赖正式库，构建并运行 Rattle ELF，退出码为 0。覆盖 0 到 960 帧，逐字节核对正常展开和尾部，检查奇数长度、`usize::MAX - 1` 和少一字节的缓冲区被拒绝且数据不变。

临时脚本及日志位于本机 `build/mono-pcm-lab/`。播放器调用点和集成测试由主项目另行处理。
