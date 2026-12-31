# RattlePlayer 项目交接

## 技术决策

- 使用 Rattle 自研播放核心，允许通过系统接口输出。当前 `pacat` 只接收裸 PCM；没有用 FFmpeg、MPV 或 VLC 解析 WAV。
- 保留项目级官方技能，规则见 [AGENTS.md](../AGENTS.md)。在 DeepSeek Harness 中请以本仓库为工作目录打开会话，查找 `/rattle` 和 `/antt`。在 DSH 的 PowerShell 工具内运行 `& .\scripts\check-skills.ps1` 可独立检查本机技能发现器。已使用桌面版 0.4.0-rc.2 在项目根与 src 子目录实测：两套技能均可发现、读取，模型及用户调用标记均为真。这不代表其他工作目录中的会话已挂载或加载技能。
- 上游快照：[anthropics/rattle 的 skills 目录](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56/skills)。`rattle`、`antt` 两个目录及三份参考文档按原样复制。上游 [LICENSE](../.agents/upstream-rattle/LICENSE) 和 [NOTICE](../.agents/upstream-rattle/NOTICE) 随该快照提供。播放器项目采用 [Apache-2.0](../LICENSE)，第三方声明见 [NOTICE](../NOTICE)。更新上游时核对提交及文件差异。

## GitHub 首次公开发行准备 · 0.12

公开基线为 `8a7bcef`。GitHub Actions [首次运行](https://github.com/feiwell/RattlePlayer/actions/runs/52956668880) 在 Ubuntu 24.04 和 Windows 2025 上通过 `python -B tests/check.py`。这是 Rust 兼容回归。此次未重新构建 Rattle 或执行形式化证明。发布包沿用性能版的免证明 ELF，SHA-256 为 `75f200a1418d78548c3c89b63e9fbedfb6ba36e21e48f7fb2c2728493308dad2`。证明范围见[验证进度](VERIFICATION.md)。

发布 ZIP 在 450 个原始文件之外补入项目 LICENSE、NOTICE 和两个 Tcl/Tk 许可副本。454 项 CRC 通过，原始文件解压内容逐项相同。发布 ZIP SHA-256 为 `d9e3f815821874935381c5700f7d6a75bdf5dcb8af21301bf9b34ee6b09fa444`。按[便携说明](PORTABLE.md)运行解压后的 `RattlePlayer.exe --self-test`，隐藏 Tk 和 waveOut 静音自检退出码为 0。首页 GIF 使用同一版程序播放原创 Twilight 样片，离屏采集 96 帧，时长 8 秒。性能图引用既有[实测记录](PERFORMANCE.md)，未重测吞吐。

## 性能测试版 0.12 · 2026-12-31

按用户要求暂停形式化证明工作，默认 `//:rattleplayer` 改为 `proved = False`、O3、全程序优化与 SIMD。该目标供日常构建、本地播放、基准和打包使用，只在受控环境处理可信样本。原有证明材料和手动构建目标 `//:rattleplayer.checked` 分开留存。本轮没有运行证明或更换播放内核。

- `scripts/wsl.sh test` 在构建前撤销当前目标的旧测试记录。回归前后核对 D 盘源码、WSL 副本、测试输入和 ELF。构建使用独占锁，基准、互操作检查和导出使用共享锁。`build-status` 报告实测性能版的 ELF SHA-256。
- 文件模式先交付首包，再按格式批处理。48 kHz PCM16 WAV 减少管道写入次数，其他采样率的长 WAV 按完整 FIR 周期并行。FLAC 按候选帧头分组，每组独立核对 CRC、样本及字节边界。非 48 kHz FLAC 的跨区 FIR 包在汇合后补齐。MP3 从分组前的比特储备和合成状态预热，任务完成后按序写出。控制协议保留按需取块，文件吞吐与设备延迟分开测。
- AVC 在不少于 3000 个宏块、2 至 4 个整行切片时可并行解码，分片预计算去块强度，按原顺序滤波。HEVC 单切片 WPP 在编码宽高至少 1280×720 且 CTU 为 32 或 64 时走四路行重建。各行发布未滤波的底边及第二个 CTU 的概率状态，独立去块后再处理行间边界和 SAO。线程不足可退回串行路径。
- 显示缓存优先保留即将显示的重排帧并复用已淘汰的缓冲区。新增可选请求让核心在发送当前帧时提前解码一幅图。Windows 通过单独的帧管道接收载荷，音频设备时钟决定播放进度。大图转换在后台进行，普通 Main 10 SDR 可由核心直接生成 RGB8，HDR 和宽色域仍用桌面映射。默认原始 YUV 请求保持原布局。
- 同机 FFmpeg 对照、复测命令和适用范围见[性能记录](PERFORMANCE.md)。下文过往版本的证明与计时结果均对应当时的源码和构建模式。

## 已验证基线 · 2026-12-30

WSL2 Ubuntu 中已完成官方自举，Stage 4 与 5 二进制一致。默认构建生成 Linux x86-64 程序。`src/main.rt` 进入 `src/wave.rs`，`src/audio.rs` 处理多位深和滤波，`src/control.rs` 处理单曲交互。支持 WAV、FLAC 和 MPEG-1 Layer III，以及部分 AVC/AAC 和独立帧视频，范围见 [运行说明](../README.md#视频播放范围)。音频输出固定为 48 kHz 双声道 S16LE。已有 Windows Python/Tk 窗口、Windows x64 EXE 启动器和便携测试包，核心仍需要 WSL2 Ubuntu。静音样本通过音频通道，尚未人工试听有声样本。

各采样率共用 `Track`，每块为完整重采样周期的整数倍（末块除外），至多输出 960 帧。48 kHz 无滤波，16 位保留直接路径。其余采样率已由线性插值改为 64 抽头 Blackman 窗 sinc 多相 FIR；按较低奈奎斯特频率的 92% 设截止点，每相 Q24 系数和校正为 1。Q31 样本与系数用 64 位累加，最终舍入并饱和至 S16。每块沿用前 31 帧历史和后 32 帧预读，首尾延拓，输出总长度向上取整。未实现抖动或原位深直通。

## FLAC 解码

- `src/flac.rs` 处理原生 FLAC 的 STREAMINFO、位流读取、固定/可变分块、常量和原样子帧、固定预测与 LPC、分区 Rice/Rice2 及逃逸编码、冗余低位和立体声还原。帧头 CRC-8、帧 CRC-16 检查通过后才向共享 Q31 → FIR → S16LE 路径交付样本。不核验全曲 MD5。桌面单独读取 Vorbis 注释和 PICTURE，不参与音频解码。
- `tests/flac_vectors.py` 由原始整数样本构造有效流及异常流，定位用例包括回跳、跨块、短尾、有效及错误的 SEEKTABLE 偏移。桌面使用静音 WAV → FLAC → WAV 混合队列和 44.1 kHz FLAC 第 66150 帧暂停恢复测试；未人工试听。

## MP3 解码

- `src/mp3.rs` 扫描帧头并索引帧起点和主数据起点。每个 MPEG-1 音频帧提供 1,152 个源样本/声道。根据 `main_data_begin` 从前面帧的主数据恢复最多 511 字节比特储备。跳转时重置每声道合成状态并预解码前一帧；共享 FIR 仍单独预读历史。
- `src/layer3.rs` 以每个粒度、声道的位数为读取上限，解码比例因子和 Huffman 对/四元组，完成反量化、短块重排和 M/S 还原。`src/synthesis.rs` 做[消混叠、IMDCT、重叠相加与合成](MP3-WINDOW.md)，交给已有的 Q31 → S16LE 输出链路。
- `src/mp3_tables.rs` 是数值表。`scripts/mp3_tables.py` 按 SHA-256 核验[固定版本的 CC0 码表来源](https://github.com/lieff/minimp3/blob/928adbca79502dbeb4cd6dc8194c31c36228e221/minimp3.h#L768-L787)，还原码字、校验前缀并生成二叉树。构建不下载或链接该头文件。桌面 `desktop/media.py` 扫描帧头、ID3 和 Xing，不解码音频。
- 默认 `test` 运行无需外部音频库的结构用例。另用 `mp3-interop` 比较独立合成样本。非 48 kHz 时参考解码后的 S16 WAV 与 MP3 走同一重采样器，所以这项比对不是独立验证 FIR；频谱另有测试。支持边界和入口见 [README](../README.md)。

## 交互播放

- 从项目根目录执行 `wsl -d Ubuntu -e bash scripts/wsl.sh control /mnt/d/music/sample.wav`。按键见 [运行说明](../README.md#交互播放)。`play` 走 `--file` 文件窗口，`tone` 使用无参数管道模式。
- `src/control.rs` 负责暂停、音量、静音和跳转；`src/wave.rs` 按 RIFF 实际块布局计算音频起点。跳转时向下对齐至 `rate / gcd(rate, 48000)` 源帧的整数倍，丢弃旧窗口并从目标前最多 31 帧开始重读。越过末尾会结束当前曲目。音量按重采样后的有符号 PCM 缩放，半值远离零舍入。
- `--control <文件>` 打开 WAV、FLAC 或 MP3 后先返回一个状态包，之后每条命令返回一个包（`q` 直接退出）。包头为小端 `<IIIHBB`：源帧位置、总源帧、源采样率、随包 PCM 字节数、音量百分比、标志（位 0 暂停，位 1 静音）。`.` 拉取下一块，暂停时不推进；最后一个包发送后退出。`v` 后接 1 字节绝对音量 0–100，`j` 后接 4 字节小端无符号源帧位置，短包和非法音量返回失败。这个输出不能直接接 `pacat`。
- `scripts/terminal.py` 通过标准输入读终端按键，按时取块并剥离状态头，状态写到标准错误。`pacat` 请求 60 ms 延迟，不代表实测延迟。下一步宜在真实终端用可信有声 WAV 核对暂停、跳转的听感与设备缓冲延迟。
- `control` 接受多个路径，终端层安排顺序、随机及循环，每首重新启动单曲核心并在拉取第一块前恢复音量、静音和暂停状态。整个队列复用一个 `pacat` 进程，不保证无缝切歌。手动 `N/P` 覆盖单曲循环；`R` 循环模式；`S` 打乱后续顺序。遇到解码错误会中止队列。

## Windows 桌面窗口

- `RattlePlayer.pyw` → `desktop/app.py`。使用 Tk 窗口、Pillow 离屏绘制、NumPy 对最新 PCM 作双声道 FFT。`desktop/media.py` 只提取媒体信息，按需加载封面。`desktop/drop.py` 注册窗口级 Windows 文件拖放。`scripts/playlist.py` 由终端和桌面共享。
- `desktop/transport.py` 在工作线程中通过 `wsl.exe` 启动 Rattle 核心，源码版走 `scripts/wsl.sh desktop`，便携包直接执行包内静态 ELF。默认用 `desktop/win_audio.py` 调用 WinMM waveOut，5 块异步缓冲，按设备回收节奏取块，暂停时停设备，跳转时重置旧队列，正常结束等待排空。源码版可设 `RATTLEPLAYER_AUDIO=wsl` 走 `scripts/wsl.sh sink` → `pacat`。文件须在可映射到 `/mnt/<盘符>` 的本机磁盘。首次导入默认暂停；切歌重建播放进程，不保证无缝。详见 [桌面运行说明](../README.md#windows-桌面版)。
- `scripts/portable.py` 由本机现有 CPython 3.14 x64、内置 Tcl/Tk 9、Pillow、NumPy 和编译好的 Rattle 核心构建目录式测试包。`scripts/Launcher.cs` 仅作启动器，不参与解码。`python314._pth` 和隔离参数排除系统 Python 与用户包。`scripts/export-core.sh` 核对源码并导出核心和许可声明。包内只含三种合成静音样本，不带播放会话。使用条件见 [便携说明](PORTABLE.md)。
- `desktop/session.py` 读写 `%LOCALAPPDATA%\RattlePlayer\session.json`，采用同目录临时文件和原子替换。只由桌面入口显式启用，测试使用临时路径。上限 4 MiB、2000 项队列、50 首历史。以原始顺序和排列索引保留重复曲目，恢复时过滤不可用文件，按路径、大小、修改时间和采样率匹配断点。传输线程在第一次请求 PCM 前用 `j` 跳转到记录的源帧，普通启动保持暂停。`Ctrl+M` 切换 520×158 迷你模式；Tk 调整窗口样式会重建包装 HWND，需先解除拖放、再重新注册。`Ctrl+H/L` 打开最近播放/播放列表。

## HEVC 色彩与 HDR 转 SDR 0.11

当前交付 `build/HEVC-0.11-x64/RattlePlayer`，保留 0.10。打开 `Color-PQ.mp4` 与 `Color-HLG.mkv` 对比相同 10 位码值在不同传递特性下的灰阶，或用 `Twilight-10-Tracks.mkv` 测试多音轨。格式行显示当前视频的色彩转换。核心在 HEVC 帧通道支持 `0xfffffffe` 查询 SPS VUI 的范围、原色、传递特性与矩阵。桌面按标记选择有限或全范围、BT.601、BT.709、BT.2020 非恒定亮度矩阵。PQ 和 HLG 经静态映射输出 RGB8 SDR。协议、映射假设和复测见 [HEVC](HEVC.md)。

限制包括仅容器标记无法生效、色度位置未校正、饱和色裁剪、无动态映射或原生 HDR 输出。下一步可优先补充 MP4 colr 与 MKV Colour 的缺省回退和冲突用例，再扩展 AVC 色彩信息。HEVC 仍不支持 HRD、多切片、瓦片或长期参考。

## HEVC Main 10 与 SDR 预览 0.10

0.10 交付 `build/HEVC-0.10-x64/RattlePlayer`，保留 0.9。首选 `Twilight-10-Tracks.mkv`（三音轨、双字幕）或 `Twilight-10.mp4`。HEVC 的工作平面和参考图像均用 u16，按位深调整 QP、预测、变换、运动补偿、去块和 SAO。`src/video.rs` 在验证 SPS 后选择编码 6（旧 I420）或 7（原生 yuv420p10le），10 位在每个小端 u16 的低位。桌面 `desktop/video.py` 分条带把 10 位 YUV 按有限范围 BT.601 算至 RGB8；实际预取受 24 MiB 与 4 帧双重限制。见 [HEVC 范围与复测](HEVC.md)。

0.10 是 10 位解码、8 位 SDR 显示，不是原生 HDR 输出。下一步可优先处理 VUI 的矩阵、范围和传递特性，再验证 BT.709、BT.2020、PQ/HLG 到 SDR 的色调映射。仍不支持 HEVC 多切片、瓦片、长期参考、HRD、12 位或 H.264 10 位。未验证 4K 实时性能。

## HEVC 双向预测与显示重排 0.9

0.9 交付 `build/HEVC-0.9-x64/RattlePlayer`，保留 0.8。首选 `Twilight-B-Tracks.mkv`（三音轨、双字幕）或 `Twilight-B.mp4`。0.9 在 8 位逐行 4:2:0、单层、单切片的基础上支持 HEVC I/P/B、B 金字塔、短期多参考、显式加权、多个时间子层和部分 CRA 开放 GOP。`src/hevc_dpb.rs` 按 RPS 管理完整 POC 和参考列表，`src/hevc_mv.rs` 与 `src/hevc_mc.rs` 负责双列表候选和像素补偿。`src/video.rs` 将编码 6 接入原有显示排列；连续解码与随机起播对 RASL 的处理不同。见 [HEVC](HEVC.md)。

不支持 Main 10、长期参考、tiles、多切片、自定义量化表、HRD 或 HDR 显示。下一阶段建议先扩展 10 位解码并验证原始 10 位样本，再处理显示转换。当前画面通道仍是 8 位 I420，桌面色彩转换固定为有限范围 BT.601。长 GOP 冷启动或回跳可能需要解码更多参考图片。

## HEVC 播放 0.8

0.8 交付 `build/HEVC-0.8-x64/RattlePlayer`，0.7 保留。首选 `Twilight-HEVC-Tracks.mkv`（三音轨、中英文字幕）或 `Twilight-HEVC.mp4`。`src/isobmff.rs`、`src/mkv.rs` 识别 hvcC，`src/video.rs` 通过编码 6 使用新的 `src/hevc.rs`，共用原有 I420 通道、异步预取和音轨选择。HEVC 实现包含单切片 IDR、单前帧引用 P、WPP 串行解码、时间运动预测、去块和 SAO。详见 [HEVC 范围与复测](HEVC.md)及 [CABAC 数值表许可](HEVC-TABLES.md)。

不支持 HEVC B 帧、多个活动参考、开放 GOP、Main 10、tiles、多切片、实际加权预测、HRD 或 HDR 显示。下一步推荐先扩展短期参考队列、B 帧及显示重排，再评估 10 位路径。现有 AVC 多参考逻辑不可直接套用到 HEVC 的 RPS。

## MKV 多音轨、内嵌文本与 AC-3 0.7

0.7 交付 `build/Tracks-0.7-x64/RattlePlayer`，可用 `Twilight-Tracks.mkv` 验证 `A` 切音轨、`T` 切字幕轨、`V` 显隐、`Ctrl+T` 加载外挂。`src/mkv.rs` 提供 RPT1 目录和按 TrackNumber 选轨；`src/video.rs` 统一处理压缩音频定位。`src/ac3.rs`、`src/ac3_alloc.rs`、`src/ac3_synth.rs` 自研标准 AC-3 帧解码、位分配及合成。`desktop/tracks.py` 按需读取字幕包。窗口或全屏的「音轨与字幕」入口会打开 Tk 菜单；当前格式行随选择更新，播放列表显示文件默认编码。详见 [MKV 轨道协议与限制](MKV.md)和[位分配数表](AC3-TABLES.md)。

暂不支持 E-AC-3、DTS、图形字幕和 H.265。AC-3 下混到双声道，不混入 LFE，不应用对白归一化或 DRC。换轨会重建核心，不保证无缝；重新打开使用默认音轨。大文件索引重复扫描、可见窗口操作与听感、更多真实封装的时钟偏差仍需复测。

## MKV 与外挂字幕 0.6

0.6 交付目录 `build/MKV-0.6-x64/RattlePlayer`，保留 0.5。`src/ebml.rs` 处理有界窗口、长度和 lacing；`src/mkv.rs` 建轨道、解码顺序索引与微秒显示时间线，复用原 AVC 和 AAC-LC / PCM16LE 路径。`src/video.rs` 支持音轨提前裁剪及延后补零。`desktop/subtitles.py` 在元数据线程解析外挂 SRT 和 ASS 文本，`desktop/app.py` 按实际播放位置查找，`desktop/view.py` 叠加显示。0.6 仅支持本地单 Segment、单路 H.264 与可选单路连续音频，不显示内嵌字幕或 ASS 样式。

## AVC 多切片与桌面预取 0.5

0.5 交付目录 `build/AVC-0.5-x64/RattlePlayer`。`src/avc.rs` 按宏块起点划分连续同类切片；熵状态、运动和帧内预测不跨片。`src/deblock.rs` 在整帧重建后按片参数滤波，`src/dpb.rs` 每帧只提交一次。`src/cavlc.rs` 兼容 High 扩展前缀。`desktop/video.py` 用一个后台线程预取最多 4 张画面（预取 I420 上限 24 MiB），与当前画面的颜色转换并行。支持范围、测试片和基准复测见 [AVC/AAC](AVC-AAC.md)。0.5 不支持乱序切片、混合切片类型、FMO、长期参考、10 位、隔行、H.265 或 MKV。

## AVC Main / High 播放 0.4

新版 `build/AVC-0.4-x64/RattlePlayer`，旧 0.3 仍保留。`src/cabac.rs`、`src/syntax.rs` 加入 CABAC 算术和语法解码；`src/high.rs` 增加 8×8 变换和帧内预测；`src/dpb.rs`、`src/inter.rs`、`src/deblock.rs` 管理短期多参考、双向运动、加权、B 帧及滤波。CABAC 数字表转录与许可见 [CABAC](CABAC.md)。`src/isobmff.rs` 按 CTTS v0/v1 生成显示排列，编码样本和同步点仍按解码顺序；`src/video.rs` 缓存重排帧并在回跳未命中时重建。实际限制见 [AVC/AAC](AVC-AAC.md)。

## AVC / AAC 播放 0.3

`src/avc.rs` 与 `src/aac.rs` 接入现有 MP4 采样表与控制协议，新增 RPV2 头和 `--frames` 图片通道。范围和复测详见 [AVC 与 AAC](AVC-AAC.md) 和 [AAC 数值表声明](AAC-TABLES.md)。本机交付目录 `build/AVC-x64/RattlePlayer`，同目录 `Twilight.mp4` 为原创 8 秒 AVC + AAC-LC 样片。旧 0.2 的限制在下节保留，不适用于 0.3。

## 视频播放 0.2

- `src/avi.rs` 扫描单 RIFF 的 `hdrl`、`movi` 和 `rec `，不依赖 idx1。`src/isobmff.rs` 读取非分片 MOV/MP4 的 `moov`（上限 64 MiB），以 stts、stsc、stsz 和 stco/co64 建索引，检查每帧落在 mdat 内。仅支持独立 JPEG / PNG 或 AVI BGR24；无 H.264、H.265、AAC 或 MKV。拒绝不支持的主音轨，不静默丢弃音频。
- `src/video.rs`：`--probe FILE` 返回 `<4sIIIIIIQQ`（RPV1、宽、高、编码、源采样率、声道数、帧数、每秒 ticks、总 ticks）；`--video FILE` 追加每帧 `<QQI`（PTS、文件偏移、字节数），之后使用既有控制协议。编码 1/2/3/4 对应 JPEG/PNG/BGR24 倒置/正向。PCM16 音频块按累积长度二分定位，沿用原重采样、增益和定位协议，无声轨用 48 kHz 时间线，不打开声卡。
- `desktop/video.py` 在本地按索引读取当前画面，用 Pillow 做单张图像解码，非自研 JPEG/PNG 编解码器。`desktop/transport.py` 以 waveOutGetPosition 的播放游标为视频时钟，定位时清除设备缓存并重置基点；无声轨及 WSL 音频回退按单调时间。Tk 取最新画面，不积压旧帧。测试和打包见 [README](../README.md)。

## 验证记录

0.12 起按用户要求暂停证明，记录见本节末尾。早期记录中的默认目标配置只对应各自的历史版本。官方编译器自举的信任边界与播放器的证明范围分开记录。

2026-12-30 · 44.1 kHz 支持：在 Windows 项目根目录复测，未关闭证明，也未新增重采样功能契约或手写证明。

- Rust 兼容：`python tests/check.py` 与 `wsl -d Ubuntu -e bash scripts/wsl.sh host-test` 各通过 42 项。
- Rattle：`wsl -d Ubuntu -e bash scripts/wsl.sh test` 默认构建通过，实际 ELF 通过同一组 42 项。重采样用例按绝对输出时刻计算参考 PCM，逐字节检查单/双声道、符号及舍入、周期与块边界、整秒长度；另测错误字节率、半帧及截断。
- 运行检查：`tone` 和 `play` 均用 `tests/tone.py` 的 1 秒测试音，将 `pacat` 临时替换为 PCM 检查函数，均得到 192,000 字节；三个时段的左右峰值为 `(1000, 0)`、`(0, 0)`、`(0, 1000)`。未外放，不能据此确认扬声器效果。

2026-12-30 · 播放控制：默认构建没有新增豁免；未给播放状态、音量或定位添加功能正确性证明。

- `python tests/check.py` 和 `wsl -d Ubuntu -e bash scripts/wsl.sh host-test`：Windows/WSL Rust 各通过 42 项 WAV 和 26 项控制测试。覆盖暂停时定位、重采样预读清除、静音恢复、正负样本舍入、音量及跳转边界、截断和命令错误。
- `wsl -d Ubuntu -e bash scripts/wsl.sh test`：Bazel 默认构建通过，Rattle ELF 通过上述 68 项及伪终端集成检查（含方向键、静音和恢复后的 PCM、退出/自然结束/出错时恢复终端）。测试不连接音频设备。
- 单独实测：WSLg 初次直接查询设备时连接被拒，运行 `wsl -d Ubuntu -e bash scripts/wsl.sh status` 后识别为 RDPSink。用 1 秒 44.1 kHz 单声道全零 WAV 运行 `control`（伪终端）及 `play`，真实 `pacat` 管道均返回 0，交互进度到 100%。未验证有声听感。

2026-12-30 · 多格式、带限重采样及播放列表：默认 Bazel 目标，未关闭证明或新增豁免；以下结果是运行测试，不是算法正确性证明。

- `python tests/check.py`、`wsl -d Ubuntu -e bash scripts/wsl.sh host-test`、`wsl -d Ubuntu -e bash scripts/wsl.sh test`：Windows Rust、WSL Rust、Rattle ELF 各通过 173 项 WAV、36 项控制和 4 项频谱检查。包括 11 × 5 × 2 种采样率/编码/声道组合，整轨卷积逐字节比对分块与跳转结果，以及浮点异常、扩展 GUID、有效位数和声道掩码检查。WSL 集成另通过伪终端单曲及队列测试。
- 正弦测试信号各 0.2 秒，排除首尾各 10 ms。44.1 kHz 输入的 16 kHz 与 96 kHz 输入的 1 kHz 信号，输出与理想输入 RMS 比分别为 1.0000547、1.0000098；96 kHz 输入的 30 kHz 与 88.2 kHz 输入的 32 kHz 信号分别为 0.0000612、0.0000516。仅代表这些频点和测试条件，不是全频段保证。
- 独立运行 `control` 混合队列：96 kHz PCM24、11.025 kHz PCM8、88.2 kHz float32 各 1 秒双声道静音。先验证分别输出 192,000 字节全零 PCM，再通过伪终端和真实 WSLg RDPSink 顺序播放，三首均到 100%，退出码 0，终端状态恢复。

2026-12-30 · Windows 桌面版与滑块协议：未关闭证明或新增豁免；UI、跨进程播放与新控制命令的功能正确性未作形式化证明。

- `python tests/check.py`、`wsl -d Ubuntu -e bash scripts/wsl.sh host-test` 和 `wsl -d Ubuntu -e bash scripts/wsl.sh test`：Windows Rust、WSL Rust、Rattle 默认构建 ELF 各通过 173 项 WAV、42 项控制、4 项频谱检查，另通过伪终端与队列回归。
- Windows 端 `python tests/media_test.py -v` 7 项、`python tests/transport_test.py -v` 2 项、`python tests/desktop_test.py -v` 4 项通过。隐藏 Tk 窗口注册拖放，导入两首静音 WAV，验证首次暂停、75% 定位、音量和静音跨曲、自动切歌、自然结束、移除与清空。实际调用 WSL 核心及音频设备。`python tests/desktop_test.py --preview` 可复现离屏示例，不是操作系统截图。
- 后续手动检查：在可见窗口中确认资源管理器拖放、文件选择框、鼠标拖动、系统 DPI 和有声输出延迟。当前没有实测可见窗口交互或人工试听结果。

2026-12-30 · 播放记忆与迷你模式：未修改 Rattle 源码、默认构建配置或证明范围。`python tests/check.py`、`wsl -d Ubuntu -e bash scripts/wsl.sh host-test`、`wsl -d Ubuntu -e bash scripts/wsl.sh test` 分别通过 173 项 WAV、42 项控制、4 项频谱，集成另通过伪终端及队列检查。

- `python -W error::ResourceWarning -m unittest discover -s tests -p "*_test.py" -v`：Windows 桌面 19 项通过。临时目录内关闭及重建隐藏 Tk 窗口，实际 WSL 核心确认 44.1 kHz 静音样本在第 66150 源帧暂停恢复，音量 31%、静音、列表循环和随机状态保持。验证最近播放重开、清空历史不清空当前队列、失效断点、缺失文件、损坏记录、原子替换失败和历史上限。
- `python tests/desktop_test.py --preview` 检查离屏布局。隐藏窗口原生标志 `WS_EX_ACCEPTFILES` 在标准→迷你→标准三次检查均为真；尚未手动从资源管理器拖入文件，也未验证有声听感、前台窗口切换和多屏 DPI。

2026-12-30 · FLAC 定位：`src/flac.rs` 现通过二分查找选择不晚于目标的最后一个索引点。起始点恒为 `(0, 0)`，读取定位表和解码中追加的样本位置严格递增。索引最多 65,536 项；仅优化索引查找，不改变从索引到目标的解码策略。

- 默认 Rattle 构建未关闭证明，173 项 WAV、42 项控制、4 项频谱、47 项 FLAC 流、4 项 FLAC 定位以及终端单曲和队列检查通过。未新增功能正确性证明。
- `wsl -d Ubuntu -e bash scripts/wsl.sh flac-interop`：18 项独立编码整轨比对、1,025 个索引点上的 6 次定位及 374 次暂停跳转通过。后者覆盖 11 种采样率的单声道 16 位、双声道 24 位合成样本；比较的是控制包与顺序 WAV 的对应 PCM 切片，并非听感或性能测量。

2026-12-30 · MPEG-1 Layer III：默认 Bazel 构建通过，未关闭证明、未新增豁免或算法正确性契约。已逐文件核对实际编译输入和项目源码一致。

- Windows/WSL 兼容层及 Rattle ELF 均通过 35 组 MP3 结构、静音与异常输入测试（每组同时走标准输入与 `--file`），WAV、FLAC、控制和频谱回归通过。桌面 33 项通过，含 MP3 文件导入、标签、断点、暂停定位和 WSLg 静音送出。
- `wsl -d Ubuntu -e bash scripts/wsl.sh mp3-interop`：21 组未加标签及 2 组带 Xing/Info 的合成样本均通过，逐声道最大差异 1 个 S16 量化单位。另验证错误 CRC 被拒绝、115 次跳转恢复的控制包和 PCM 与顺序输出逐字节一致。一次 44.1 kHz 联合立体声 VBR 文件模式测试，10.449 秒合成数据耗时 0.125 秒（WSL 内部临时文件、无声卡、含子进程及 I/O）。该结果不是设备延迟或所有曲目的速度保证。没有使用用户媒体或人工试听。

2026-12-30 · Windows 输出与本地便携包。未变更 Rattle 源码、默认配置或证明范围。Windows 音频接口、启动器和打包流程仅作运行测试。

- `wsl -d Ubuntu -e bash scripts/wsl.sh test` 默认构建、`python tests/check.py`、`wsl -d Ubuntu -e bash scripts/wsl.sh host-test` 均通过 173 WAV、42 控制、4 频谱、47 FLAC 流、4 FLAC 定位及 35 组 MP3；另通过伪终端和列表回归。Windows `python -m unittest discover -s tests -p "*_test.py" -v` 37 项通过，含真实设备静音队列与异常释放检查。`$env:RATTLEPLAYER_AUDIO='wsl'; python tests/transport_test.py -v` 另通过原有 3 项传输测试。
- `python scripts/portable.py`：初始目录和中文、空格、& 路径解压副本的 `--self-test` 均通过。限制 PATH 并设置无效 PYTHONHOME/PYTHONPATH，实测包内 CPython 3.14.7、Tk 9.0、NumPy 2.5.3、Pillow 12.3.0、隐藏窗口、静音 WAV → FLAC → MP3、暂停/跳转、Windows waveOut 和清理。最终 `build/Windows-x64` 目录的启动器及 `pythonw.exe` 隐藏自检也通过。归档 28,540,005 字节、420 项，CRC 与逐文件比对通过。未在其他电脑、干净系统或可见窗口中验证；未签名、未做有声试听。包中没有 Rattle 工具链，不等于已移除 WSL2 依赖。

2026-12-30 · 视频 0.2：默认配置，未关闭证明或新增豁免。没有新增解析、解码或同步的功能正确性证明。

- `python tests/check.py`、`wsl -d Ubuntu -e bash scripts/wsl.sh host-test`、`wsl -d Ubuntu -e bash scripts/wsl.sh test` 各通过原 305 项/组音频测试以及 9 个有效和 15 个异常视频用例，涵盖可变时间戳、交错音频、定位、补零/截断、偏移与长度。另通过伪终端和列表检查。
- Windows `python -m unittest discover -s tests -p "*_test.py" -v` 42 项通过，包括设备时钟选帧、静音音轨暂停和定位、无音轨、RGB 行方向、全屏离屏布局和切换音频。另用 OpenCV 仅在测试中独立写出 23.976 fps、24 帧的 MJPEG AVI/MOV/MP4，三者均通过桌面播放到末帧；OpenCV 反读样片为 192 帧、24 fps。
- 样片在 4 秒处显示第 96 帧（从 0 起算），检查了输出的 400 个 PCM 包和 8 个整秒提示音，未外放。`python scripts/portable.py` 在打包目录和中文路径解压副本中隐藏窗口静音自检通过，检查画面 0、144、191。保留旧音频版。尚未人工验证可见窗口、声音与画面的实际感知延迟或高分辨率流畅度。

- 初版 EXE 在原始环境同时存在 `NO_PROXY`、`no_proxy` 时，.NET Framework 枚举环境变量会报重复键。已改为直接继承并由 Python 入口单独清除 Tcl/Tk 库路径，不修改系统环境。重新打包后原始和隔离环境均通过，最终 `build/Video-x64/RattlePlayer/RattlePlayer.exe --self-test` 返回 0。视频包 33,579,332 字节、422 项，与解压目录逐文件一致。

2026-12-30 · AVC/AAC 0.3：未关闭证明或新增豁免，没有新增解码、缓冲区或音画同步的功能正确性证明。

- `python tests/check.py`、`wsl -d Ubuntu -e bash scripts/wsl.sh host-test`、`wsl -d Ubuntu -e bash scripts/wsl.sh test`：Windows Rust、WSL Rust 和 Rattle 默认构建 ELF 均通过既有 305 项/组音频、24 个视频用例及新增 50 帧 I420 摘要对照、96,000 对立体声 S16 采样比对、7 次视频及 5 次音频定位、6 个非法输入。另通过终端队列检查。Windows 桌面 `python -m unittest discover -s tests -p "*_test.py" -v` 44 项通过。
- 用 `tests/avc_interop.py` 与独立 FFmpeg 参考解码比对三个 MP4（480×270、320×180、352×198）：共 272 帧及 18 次视频请求的 I420 逐字节一致，15 次 AAC 跳转结果与顺序输出对应片段一致。禁用 PNS 的两份样本最大误差 1 个 S16 量化单位，默认 AAC 工具的低码率样本最大差 23、RMS 误差 1.106，双声道各自的 RMS 比值约 1.000001、1.000000。仅代表合成测试，不是任意码流或听感保证。
- `python scripts/portable.py` 原始和隔离环境、中文解压路径自检通过。`build/AVC-x64/RattlePlayer/RattlePlayer.exe --self-test` 静音确认 MP4 第 0、120、96、191 帧、末尾音频位置、旧版 AVI 及纯音频。压缩包 34,490,430 字节，424 项 CRC 和逐文件核对通过。未人工试听或验证其他机器；主要缺口是 High/Main、CABAC、B 帧、多参考帧、高分辨率实时性能。

2026-12-30 · AVC Main / High 0.4：没有关闭证明、新增豁免或算法正确性证明。

- Windows Rust `python tests/check.py`、WSL Rust `wsl -d Ubuntu -e bash scripts/wsl.sh host-test` 和默认 Rattle `wsl -d Ubuntu -e bash scripts/wsl.sh test` 三者均通过既有 0.3 回归及新增 13 份 AVC 样本的 312 帧摘要、156 次非顺序读取和 6 个异常头。Rattle 另通过终端和播放列表回归。Windows 桌面 45 项测试通过（`python -m unittest discover -s tests -p "*_test.py" -v`）。
- `tests/profile_interop.py --extra --probe-tool`（完整命令见 [对照记录](AVC-AAC.md)）在 Rattle 上通过 17 组对照。另测 426×240、640×360、1280×720 各 30 帧，Main、High 和 medium 预设的 480×270 各 192 帧；合计 23 个文件 1074 帧、230 次跳转，I420 及索引与独立解码/探测一致，AAC 对照最大差 1 个 S16 单位。初测 high-pyramid 和 640×360 因 mdhd 多计一帧被拒，已仅对满足时间表连续、整轨等速编辑等条件的重排文件兼容该差异。另对 5 段 80×64 长 GOP 独立比对 1500 帧和 50 次定位，全部一致。两批合计 2574 帧、280 次定位，结果不代表任意 AVC 码流。
- 静音桌面传输加离屏绘制：8 秒 High 样片观测 192 帧，用时 8.057 秒；1 秒 720p 动态样本观测 30 帧，用时 1.042 秒。不是可见窗口刷新率、长时间性能或人工听感测量。`python scripts/portable.py` 在原始/隔离环境及中文解压路径通过自检，最终 `build/AVC-0.4-x64/RattlePlayer/RattlePlayer.exe --self-test` 返回 0（含 High 第 0/121/1/181/191 帧）。ZIP 34,876,515 字节、426 项，CRC 和逐文件比对均通过。仍未支持多 slice、交错扫描、长期参考、10 位、H.265、MKV 等。

2026-12-30 · 0.5 多切片、桌面预取和全高清测试。没有关闭证明或新增豁免；未添加解码、预取或音画同步的功能正确性证明。

- Windows Rust `python tests/check.py`、WSL Rust `wsl -d Ubuntu -e bash scripts/wsl.sh host-test` 和默认 Rattle `wsl -d Ubuntu -e bash scripts/wsl.sh test` 全部通过 0.4 回归及 6 份多切片样本（144 帧、72 次定位、3 个滤波变体、9 个异常用例）。默认 Rattle 另通过终端和队列回归。Windows `python -B -W error::ResourceWarning -m unittest discover -s tests -p "*_test.py" -v` 通过 48 项，包含预取期间定位、切换媒体、截断和线程清理。
- `tests/profile_interop.py --slices --probe-tool` 对照 6 个样本，另测 `Twilight-Slices.mp4` 的 192 帧（核对每帧 4 个 VCL NAL）。合计 336 帧、70 次定位及时间戳/文件偏移/大小对照一致，AAC 最大误差 1 个 S16 量化单位。初测 `high-cavlc-mbs` 首个 IDR 的宏块 35、QP 0、色度 DC 出现 `level_prefix=16` 被拒，现仅对 High 支持扩展并保留回归。独立流式比较 `build/ms-bench/1080p-4slice.mp4` 的全部 720 帧：Rattle I420 与参考解码的 2,239,488,000 字节一致。
- `python -B tests/video_bench.py build/ms-bench/1080p-4slice.mp4 --render`：1920×1080、24 fps、30 秒、4 切片 High、静音双声道 AAC-LC。预取前播放 36.284 秒，观测 622/720 帧，最长间隔 183.7 ms；预取后播放 30.061 秒，观测 720/720 帧，最长间隔 126.4 ms。两次均到第 719 帧及音频位置 1440000。测量不含首帧准备时间，使用真实 waveOut 静音和离屏绘制，不代表可见窗口刷新、连续无卡顿或听感保证。
- `python -B tests/video_bench.py build/ms-bench/1080p-120s.mp4 --render`：同一 30 秒画面序列重复四次、连续静音音轨，首帧准备 0.222 秒，播放 120.057 秒，观测 2880/2880 帧，最长间隔 116.9 ms，末帧 2879、音频位置 5760000/5760000。生成命令见 [AVC/AAC 复测](AVC-AAC.md)。
- `python scripts/portable.py` 最终包通过原始/隔离环境、中文解压路径自检；最终目录 `RattlePlayer.exe` 文件版本 0.5.0.0，`--self-test` 静音通过，含单切片和四切片 High 第 0、121、1、181、191 帧。ZIP 35,237,863 字节，427 项 CRC 及解压逐文件核验通过。未在其他机器或可见窗口验证。

2026-12-30 · 0.6 MKV 与外挂文本字幕。沿用默认构建，没有关闭证明、增加豁免或补写容器解析、音画同步、字幕正确性的功能契约与证明。

- Windows Rust `python -B tests/check.py`、WSL Rust `wsl -d Ubuntu -e bash scripts/wsl.sh host-test` 和 Rattle 默认构建 `wsl -d Ubuntu -e bash scripts/wsl.sh test` 均通过 0.5 回归和 MKV 的 192 个视频包、12 次画面请求、384000 对 AAC 样本、5 次 AAC 定位、9 组合成时间线和 20 个异常输入。Rattle 另通过伪终端和播放列表测试。`python -B -W error::ResourceWarning -m unittest discover -s tests -p '*_test.py'` 桌面 61 项通过，含字幕重叠、手选替换、暂停回跳、记录恢复及切换媒体。
- 最终随包 ELF 对 `Twilight-MKV.mkv`：192 帧与 11 次额外请求的 I420 同独立 FFmpeg 解码逐字节一致，按首帧归零的时间戳、有效载荷偏移与大小符合 ffprobe 结果（本片块头 4 字节）。参考音轨丢弃首 1024 采样后，384000 对 S16 输出最大差 1。初测 44.1/32 kHz 双声道 AAC 因 CodecDelay 被拒，补充显式延迟处理和防止音轨填充延长视频后，与 44.1/48 kHz PCM16、无声样本共 5 个文件均输出 8 秒、1536000 字节；48 kHz PCM16 另与参考完全一致。
- `python -B tests/video_bench.py build/mkv-interop/1080p.mkv --render` 最终核心：四切片 1920×1080、24 fps、30 秒，准备首帧 0.334 秒，播放 30.067 秒，观测 720/720 帧，最长间隔 130.6 ms，末帧 719，音频位置 1440000/1440000。真实 waveOut 静音、离屏绘制，未人工试听或实测可见窗口刷新率，不作任意文件无卡顿保证。
- `python -B scripts/portable.py` 通过原始/隔离环境和中文解压路径自检。最终目录启动器版本 0.6.0.0，`--self-test` 通过，含 MKV 第 0/96/180/191 帧、SRT 自动加载、CC 关闭和 ASS 替换。ZIP 35,613,844 字节，431 项 CRC 及逐文件核对通过，SHA-256 `bfbde5055993ed4c94335548bb3417472ad3e6f26e2ca5d278f6ad19907f38b6`。未在其他机器验证。

2026-12-30 · 0.7 MKV 多轨与 AC-3。默认 Bazel 检查未关闭，未新增豁免或功能正确性证明。

- Windows Rust `python -B tests/check.py`、WSL Rust `wsl -d Ubuntu -e bash scripts/wsl.sh host-test` 和 Rattle 默认构建 `wsl -d Ubuntu -e bash scripts/wsl.sh test` 全部通过原有回归及 3 音轨、8 条内嵌字幕、21 次音频定位、12 次视频请求、10 个错误选择、2 个 AC-3 CRC 区损坏测试。Rattle 另通过伪终端和播放列表检查。
- `python -B tests/ac3_interop.py --dither-check --reference $ffmpeg`：独立对照 8 个 MKV，包括 32/44.1/48 kHz、单声道、立体声、耦合和 5.1 归一化下混。共 3,072,000 对输出含末尾补零，56 次定位与顺序输出相应切片逐字节一致。初次统一峰值限 30 时，默认 192 kbps 立体声出现 35/19；同一压缩流在参考解码器内做 16 组不同抖动相位自比，峰值范围 27–46/15–25，RMS 1.397–1.798/0.771–0.996。项目该组 RMS 1.549/0.893。现按信号分组设峰值与 RMS 门限；随包 AC-3 峰值 7/9，单声道和 448 kbps 立体声峰值 1。非逐位相同，不代表任意码流或听感保证。
- Windows `python -B -W error::ResourceWarning -m unittest discover -s tests -p '*_test.py'` 70 项通过。真实 Tk 菜单命令在隐藏窗口中调用（不弹出），实测 4 秒暂停位置由 48 kHz 的 192000 帧切到 44.1 kHz 的 176400 帧，显示索引 96、英文字幕、静音、23% 音量及默认时基断点保留。另测播放中切换、外挂优先和切片后迟到字幕丢弃。未做可见窗口操作或人工试听。
- `python -B scripts/portable.py`：原始、隔离环境及中文解压路径通过，最终目录 EXE 0.7.0.0 的 `--self-test` 静音通过 AAC → AC-3 → PCM → AAC → AC-3 和双语字幕切换。ZIP 36,072,997 字节，434 项 CRC 和逐文件比对通过，SHA-256 `1e5a6a4e6f99b61f7daab3555ba67e124d38fdbc70080a1c1ce41660336e8cff`。未在其他机器验证。

2026-12-30 · 0.8 HEVC。沿用默认 Bazel 检查，未关闭证明或增加豁免，没有新增 HEVC 解码或音画同步的功能正确性证明。

- Windows Rust `python -B tests/check.py`、WSL Rust `wsl -d Ubuntu -e bash scripts/wsl.sh host-test`、默认 Rattle `wsl -d Ubuntu -e bash scripts/wsl.sh test` 都通过原 0.7 回归和 HEVC 540 帧 I420 摘要、120 次视频定位、MP4/MKV AAC 对齐及 8 次音频定位、24 个无效输入。Rattle 另通过伪终端和播放列表测试。Windows `python -B -W error::ResourceWarning -m unittest discover -s tests -p '*_test.py'` 71 项通过，包括 HEVC 的 MKV 多轨字幕、切换到 MP4 及跨容器第 96 帧 RGB 对照。
- Rattle `tests/hevc_interop.py --extra --extended`（完整命令见 [HEVC](HEVC.md)）对照 21 份短片和两份完整样片，636 帧、230 次视频跳转、索引和时间戳一致，768000 对 AAC 输出最大差 1 个 S16 量化单位。另对 320×180、640×360、1280×720 各 48 帧及各 6 次定位做独立 I420 对照；1080p 的 MP4 和 MKV 各 360 帧、随包三音轨 HEVC MKV 192 帧流式逐字节一致。上述 29 个文件合计 1692 帧、248 次额外定位，包含相同画面的不同封装，非独立内容计数；不与默认回归累加。
- `python -B tests/video_bench.py build/hevc-more/1080p.mkv --render`：1920×1080 24 fps、15 秒、WPP、时间运动预测，准备首帧 0.433 秒，播放 15.106 秒，观测 360/360 帧，最长间隔 140.9 ms，末帧 359、音频位置 720000/720000。真实 waveOut 静音加离屏绘制，未测可见窗口刷新率或人工听感，不保证无卡顿。
- `python -B scripts/portable.py` 在原始、隔离环境和中文解压路径通过自检。最终 EXE 版本 0.8.0.0，`--self-test` 通过，含 HEVC 选轨、双语字幕、跨封装定位和末帧。ZIP 36,933,565 字节，437 个文件 CRC 和逐文件比对通过，SHA-256 `61018ce365f21ef3f097a18900592c93d4d1f6eca0b7f51f72a4e0d3a2f2e76c`。测试编码器 imageio-ffmpeg 0.6.0 仅安装到 `build/hevc-tools`，未打入便携包。

2026-12-30 至 31 日 · 0.9 HEVC 双向与多参考。沿用默认 Bazel 检查，未关闭证明、增加豁免或新增 HEVC 参考管理、解码和显示顺序的功能正确性证明。

- Windows Rust `python -B tests/check.py`、WSL Rust `wsl -d Ubuntu -e bash scripts/wsl.sh host-test` 和 Rattle 默认构建 `wsl -d Ubuntu -e bash scripts/wsl.sh test` 都通过原 0.8 及新增 HEVC P/B 固定回归（720 帧、128 次定位、20 个冷启动序列请求、8 次 AAC 定位、16 个异常输入）。Rattle 另通过伪终端和队列测试。Windows `python -B -W error::ResourceWarning -m unittest discover -s tests -p '*_test.py'` 72 项通过，含 4.125 秒处第 99 帧暂停、切换 AC-3 与内嵌英文字幕、跨关键帧回跳、断点和跨容器 RGB 比较。
- `tests/hevc_b_interop.py --extra` 在 Rattle 上对照 14 份小码流和 2 份完整样片的 720 帧及索引、160 次定位，AAC 最大差 1 个 S16 单位。另比对 160×112（384 帧，8 位 POC 低位、300 帧关键间隔）、426×240 和 720p（各 96 帧）的 MP4/MKV 共 1152 帧、36 次定位，以及 1080p 两种封装各 360 帧、多轨样片 192 帧、双时间子层 48 帧。共 26 个文件 2832 帧 I420 与参考解码逐字节一致，包含同画面不同封装，不与默认回归相加。对 160×112 与 426×240 的四份文件另用种子 907，每份 120 个伪随机位置加 30 个跨边界位置，共 600 次逐帧比对一致。
- `python -B tests/video_bench.py build/h9-more/1080p.mkv --render`：1920×1080、24 fps、15 秒、284 个 B 帧、开放 GOP，首帧准备 0.416 秒，播放 15.095 秒，观测 360/360 帧，最长间隔 139.3 ms，音频位置 720000/720000。三音轨 MKV 演示片同样测试播放 8.087 秒，观测 192/192 帧。真实 waveOut 静音及离屏绘制，不代表实际窗口刷新率、无卡顿或人工听感。

- `python -B scripts/portable.py` 与最终目录 `RattlePlayer.exe --self-test` 通过，含隔离环境、中文路径、HEVC B 多轨字幕、MP4 重排定位和自然结束。启动器文件版本 0.9.0.0。另核对最终包内 ELF 输出的第 99 帧与独立参考逐字节相同。ZIP 37,536,865 字节，439 项 CRC 及解压逐文件核对通过，SHA-256 `aabd01c141d5d83402a68c58e4bd605285025b85df190b5d5c0c6544b46799a7`。未在其他机器验证。

2026-12-31 · 0.10 HEVC Main 10。默认构建检查保持开启，未新增证明豁免，未为高位深解码、缓存或 SDR 转换补写功能正确性契约和证明。

- Windows Rust `python -B tests/check.py`、WSL Rust `wsl -d Ubuntu -e bash scripts/wsl.sh host-test` 和默认 Rattle `wsl -d Ubuntu -e bash scripts/wsl.sh test` 均通过旧版及新增 792 帧原生 10 位参考摘要、152 次视频定位、8 次 AAC 定位和 19 个异常输入；默认集成另过终端和队列。首轮 Main 10 P/B 被误判为纯帧内，已修正。`tests/host.rs` 在阻塞读取前刷新 Rust stdout，解决二进制逐帧请求的等待问题。Windows `python -B -W error::ResourceWarning -m unittest discover -s tests -p '*_test.py'` 79 项通过，包括低位对 RGB 的影响、预取与截断拒绝、换轨、暂停跳转及跨封装 RGB 对照。
- Rattle `tests/hevc10_interop.py --extra` 独立对照 19 个文件、792 帧原始 yuv420p10le 及索引、190 次跳转，AAC 最大差 1 个 S16 单位；包括 I/P/B、负 QP、WPP、SAO、加权、开放 GOP 与渐变首行连续码值 64..95。`tests/hevc10_stream.py` 另验证 160×112、426×240、720p 和 1080p 两种封装各 336、72、120、360 帧，三音轨样片 192 帧及 UHD 3840×2160 短片 12 帧。两批合计 29 个文件、2772 帧、277 次视频跳转，包含同画面不同封装，不与默认回归相加。参考工具输出原始视频时已指定 demux 时间基以免毫秒时间戳舍入。三轨 MKV 的 3 条音轨输出及控制包与 0.9 同源样片分别一致。
- `python -B tests/video_bench.py build/ten-more/1080p.mkv --render`：10 位 1920×1080、24 fps，准备 0.316 秒，播放 15.069/15 秒，观测 360/360 帧，最长间隔 111.2 ms。0.9 的 8 位 `build/h9-more/1080p.mkv` 在新核心同流程为 15.067 秒、360/360、最长 98.4 ms。10 位三音轨 MKV 演示片为 8.061 秒、192/192。真实 waveOut 静音及离屏绘制，不表示可见窗口刷新率、HDR 效果、主观听感或任意文件无卡顿。
- `python -B scripts/portable.py` 通过原始/隔离环境、中文解压路径及最终目录 `--self-test`。启动器 0.10.0.0，含 8/10 位 B 帧第 99 帧换轨、切字幕和定位检查。最终包内 ELF 的 10 位第 99 帧 388800 字节与独立参考一致，低两位 0..3 分别出现 80245、41773、32766、39616 次。ZIP 38,127,519 字节、441 项 CRC 和逐文件核验通过，SHA-256 `9bc5f45b0e2f1ed4e97b7f8001ded88be564bb9a3f2137abfc3800b2f479aa76`。未在其他机器验证。

2026-12-31 · 0.11 HEVC 色彩。沿用默认 Bazel 检查，没有关闭证明、增加豁免或新增功能正确性证明。未证明 VUI 语义、帧协议、色彩转换、并行执行或音画同步的功能正确性。

- Windows Rust `python -B tests/check.py`、WSL Rust `wsl -d Ubuntu -e bash scripts/wsl.sh host-test` 和 Rattle 默认构建 `wsl -d Ubuntu -e bash scripts/wsl.sh test` 均通过既有回归和 5 份新样片的 216 帧参考平面摘要、25 次定位、20 次穿插查询、2 种字段缺省、SPS 与容器标记冲突及 4 个异常输入。Rattle 另通过伪终端和队列测试。
- Windows `python -B -W error::ResourceWarning -m unittest discover -s tests -p '*_test.py'` 通过 89 项。新增数学对照覆盖 8/10 位、两种范围、矩阵、PQ/HLG、低位和并行条带，另用 5 份无声样片核对实际 WSL 播放、切换、定位、色条、灰阶与状态，检查 17 个错误色彩回复。普通及迷你窗口离屏渲染检查了转换标签。未测显示器实际颜色和人工听感。
- `python -B tests/color_interop.py --reference $ffmpeg` 使用本机 FFmpeg 7.1 的 zscale，对齐中心最近邻色度。3 份 SDR 与 PQ 样片各取首帧 82944 像素，RGB8 最大通道差 0。HLG 首帧中性区域 39936 像素最大通道差 1。HDR 参考路径在线性化后使用同一静态映射策略的独立双精度计算，未将 zscale 对照扩展到 HLG 彩色区域。详见 [HEVC 复测](HEVC.md#复测)。
- `python -B tests/video_bench.py build/color-bench/1080p-pq.mp4 --render` 首轮串行 21.723 秒，观测 272/360 帧。最终共享条带线程池下，同一 1920×1080、24 fps、15 秒合成片，PQ MP4 为 15.237 秒，HLG MKV 为 15.195 秒，未标记的 SDR MKV 为 15.084 秒。三者都观测 360/360 帧，最大间隔分别为 168.0、183.7、137.8 ms，音频位置均到 720000/720000。720p PQ 为 5.086 秒、120/120 帧。压力样片只修改色彩标记。真实 waveOut 静音和离屏绘制，不能据此保证无卡顿、可见窗口刷新率或 4K 实时性能。
- `python -B scripts/portable.py` 完成隔离环境及中文路径解压自检，最终目录的 `RattlePlayer.exe --self-test` 另通过，含 PQ 和 HLG 的定位后灰阶。启动器版本 0.11.0.0。ZIP 38,138,471 字节，444 项 CRC 和逐文件比对通过，SHA-256 `7440d7668dd51f70a22bf0425713e678f680ac650e76e1cd4b9f9e642a9ac15e`。未在其他机器验证。

### 2026-12-31 · 1080p 播放与 4K 重排开销

本机 i7-14700HX，Windows + WSL2 Ubuntu。测试开始时 `scripts/core_inputs.py verify` 通过，默认构建 ELF 的 SHA-256 为 `df1c12f99b523af246b9aaf1bb68487acd9b2fc36c7b008f0667174e032b49be`。工作区仍在更新，结果只对应这个构建。未修改核心或证明设置。Windows 和 WSL Rust 兼容回归见本机 `build/v12-win-4.log`、`build/v12-wsl-4.log`，默认 Rattle 回归见 `build/v12-default-4.log`。

复测用 `python -B tests/video_bench.py build/ten-more/1080p.mkv --render`，替换下表路径即可。每段各跑一次，24 fps，waveOut 静音、原尺寸离屏绘制，末帧与音频终点均到达。首帧准备不含探测。另在内存中对不同画面索引的首次快照计时，四段最长间隔均从恢复播放到第 1 号画面，最后一列剔除此间隔。脚本原有输出只报告全程最大值。未测可见窗口刷新和听感。

| 样片（相对 build/） | 首帧准备 | 播放/片长（秒） | 观测帧 | 全程最大间隔 | 后续最大间隔 |
| --- | ---: | ---: | ---: | ---: | ---: |
| ms-bench/1080p-4slice.mp4 | 235 ms | 30.031/30 | 720/720 | 96.7 ms | 69.5 ms |
| ten-more/1080p.mkv | 343 ms | 15.051/15 | 360/360 | 124.9 ms | 64.8 ms |
| color-bench/1080p-pq.mp4 | 267 ms | 15.032/15 | 360/360 | 113.8 ms | 65.1 ms |
| color-bench/1080p-hlg.mkv | 327 ms | 15.026/15 | 360/360 | 106.0 ms | 65.9 ms |

4K 诊断使用 `build/ten-more/uhd.mp4`（3840×2160 Main 10，无声，只有 12 帧）。在 WSL 内每轮重启 `~/.local/share/rattleplayer/player/bazel-bin/rattleplayer --frames build/ten-more/uhd.mp4` 子进程，先查色彩，再从首次请求计时到读完全部原始平面。按 A、B、B、A 顺序跑，A 依显示序号 0 到 11 请求，耗时 4.716、5.213 秒。B 按本片文件偏移升序请求显示序号 0、5、3、1、2、4、10、8、6、7、9、11，耗时 1.729、1.522 秒。B 仅用于隔离重排代价，不是正常播放。另测 Windows 端 `AvcReader.picture(i, True)` 顺序预取及 RGB 转换，三轮中位数 2.19 fps。测试期间有并发构建，限作短片诊断。

本片只有一个视频块和一个同步点。每帧 24,883,200 字节，`verified/frame_layout` 的 64 MiB 上限允许两个显示缓存槽。按 `src/video.rs` 的 `serve` 环形覆盖与回退逻辑模拟，A 需要解码 44 幅，B 需要 12 幅，这是推算，未在核心中计数。后续可优先保留尚未显示的重排帧，核对解码次数、峰值内存、逐帧内容和长片耗时。局部缓存上限契约不保证解码效率或音画同步。

### 2026-12-31 · 与 FFmpeg 的软件解码吞吐对照

同机 i7-14700HX，WSL2 Ubuntu 可用 20 个逻辑处理器。通过 `scripts/core_inputs.py verify` 后固定默认构建 ELF 副本（SHA-256 `1c0d8daaad7740f957af10e8ca165aff49ad0f79cd39e8849b51560dc7121714`），与上节构建不同。对照使用 imageio-ffmpeg 0.6.0 Linux x86-64 包中的 FFmpeg 7.0.2-static，仅作测试。没有修改播放器或证明配置，未另跑 Rust 兼容测试。

| 样片（相对 build/） | 帧数 | RattlePlayer fps | FFmpeg 单解码线程 fps | FFmpeg 自动线程 fps |
| --- | ---: | ---: | ---: | ---: |
| ms-bench/1080p-4slice.mp4 | 前 144 | 27.06 | 345.47 | 761.20 |
| ten-more/1080p.mkv | 前 144 | 32.60 | 174.62 | 342.62 |
| ten-more/uhd.mp4 | 全部 12 | 2.57 | 36.51 | 51.64 |

复测时将二进制和样片复制到 WSL 本地盘。Python 通过 `rattleplayer --frames FILE` 从 0 起按显示序逐帧请求，检查回复帧号与长度。FFmpeg 用 `ffmpeg -nostdin -v error -hwaccel none -threads T -i FILE -map 0:v:0 -an -sn -dn -fps_mode passthrough -frames:v N -pix_fmt FMT -c:v rawvideo -threads:v 1 -f rawvideo pipe:1`。T 取 1 和 0，FMT 分别为 AVC 的 yuv420p 和 HEVC 的 yuv420p10le。MKV 在 `-frames:v` 前加 `-enc_time_base demux` 消除时间戳舍入警告，表格采用复测结果。各模式预跑核对原始帧串联 SHA-256，三组均一致。计时另做三轮，轮换先后顺序，每轮计进程启动、解封装、解码、管道读取至进程退出，取 fps 中位数。两种接口分别为逐帧请求与连续输出，未测纯解码函数、音频或窗口渲染。部分时段有并发构建，4K 片长只有半秒。

### 2026-12-31 · 性能路径的验证记录

受影响的运行代码包括 `src/main.rt` 及其 Rust 方言模块、Rattle 标准库和 `PLAYER_DEPS` 的 22 个本地库。库名为 `audio_window`、`color_rules`、`control_packet`、`cue_search`、`display_ratio`、`ebml_bounds`、`fir_dot`、`frame_layout`、`hevc_hrd_bounds`、`hevc_order`、`hevc_qp`、`mkv_geometry`、`mono_pcm`、`movie_bounds`、`mp4_box`、`mp4_colr`、`nal_span`、`pcm_gain`、`pcm_input`、`quantize`、`slice_rows` 和 `wave_layout`。未移除这些库的契约或原有证明文件。免证明构建不从历史产物推导新结论。

- **Rust 兼容测试**。Windows `python -B tests/check.py` 和 WSL `wsl -d Ubuntu -e bash scripts/wsl.sh host-test` 各通过 67 项标量单测及对应向量。Windows 设置 `$env:RUSTUP_TOOLCHAIN='nightly-2026-05-22-x86_64-pc-windows-gnu'` 后执行 `python -B tests/check.py --simd`，通过 68 项单测和同一组向量。此兼容层使用 Rust 测试适配器。
- **Rattle 构建**。项目根目录执行 `wsl -d Ubuntu -e bash scripts/wsl.sh test` 通过，`build-status` 核对免证明 ELF SHA-256 `75f200a1418d78548c3c89b63e9fbedfb6ba36e21e48f7fb2c2728493308dad2`。没有新增已证明性质，未运行 `proof-test`。本轮结果不提供安全保证。
- **音频运行**。额外运行 `scripts/wsl.sh flac-interop` 和 `mp3-interop`。18 组外部编码 FLAC、374 次暂停定位和 6 次密集索引定位通过。21 组原始及 2 组带标签 MP3、115 次暂停定位通过。新增 FLAC 不可定位文件检查，用保持写端打开的管道验证 44.1 和 48 kHz 均按声明的采样数退出。长 WAV、FLAC 和 MP3 的并发结果及故障前缀见核心回归。
- **视频运行**。用 Windows FFmpeg 7.1 复测 1538×930 全范围 BT.709、3840×2160 开放 GOP 和 1920×1080 MKV。共 468 幅 Main 10 原始帧与 23 次定位匹配，468 张原生 SDR 预览与桌面 NumPy 转换一致。另用 FFmpeg 9.1 检查 8 组 AVC 和 5 组 HEVC WPP，混合预读、顺序、跳转和重复共 192 与 364 次响应一致。限制子进程到单个逻辑 CPU 且任务数上限设为 1、2、3、4 或不限制，AVC、HEVC 与 44.1 kHz MP3 测试样本均返回预期结果。
- **桌面和工具**。Windows `python -B -W error::ResourceWarning -W error::RuntimeWarning -m unittest discover -s tests -p '*_test.py' -v` 共 148 项，142 项通过、6 项仅 Linux 适用。在 WSL 中单独运行 `tests/build_mode_test.py`、`tests/decode_bench_test.py`、`tests/audio_bench_test.py`，9、6、6 项均通过。首次全套测试发现两处 Tk 模拟调用记录延长窗口引用，改用不保留调用历史的测试替身后复测无该警告。
- **设备与限制**。Windows waveOut 静音、全尺寸离屏绘制，音频进度按系统设备报告采样位置计算。没有人工试听、实际显示器刷新或其他机器验证。首帧和持续吞吐的计时口径及不同样本的落后项目见[性能记录](PERFORMANCE.md)。

恢复时更新本表并记录新的测试结果。

| 日期 | 目标、模式及影响范围 | 原因 | 替代测试与结果 | 恢复条件及计划 | 状态及复测 |
| --- | --- | --- | --- | --- | --- |
| 2026-12-31 | 默认 `//:rattleplayer`，包含上述全部依赖，`proved = False` | 用户要求优先优化性能、暂停证明 | 已通过性能版核心回归、Rust SIMD 单测和原始画面、PCM 对照。详见[性能记录](PERFORMANCE.md) | 用户恢复证明工作后，先单独检查契约与优化路径差异，补足覆盖后再考虑恢复默认设置 | 当前暂停。重新构建及复测使用 `wsl -d Ubuntu -e bash scripts/wsl.sh test` 和 `build-status` |
