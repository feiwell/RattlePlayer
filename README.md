![RattlePlayer — A media player with a Rattle core](docs/showcase/banner.svg)

<p align="center">
  <a href="https://github.com/feiwell/RattlePlayer/actions/workflows/core.yml"><img alt="Rust compatibility on Linux and Windows" src="https://github.com/feiwell/RattlePlayer/actions/workflows/core.yml/badge.svg?branch=main"></a>
  &nbsp; <a href="https://github.com/feiwell/RattlePlayer/releases/tag/v0.12.0"><strong>Download v0.12.0</strong></a>
  &nbsp; · &nbsp; <a href="#中文介绍">中文指南</a>
  &nbsp; · &nbsp; <a href="https://github.com/feiwell/RattlePlayer/discussions">Discussions</a>
  &nbsp; · &nbsp; <a href="LICENSE">Apache-2.0</a>
</p>

**RattlePlayer** plays local media with software decoders written in [Rattle](https://github.com/anthropics/rattle). It reads MP4 and Matroska, decodes subsets of H.264, HEVC (including Main 10), AAC and AC-3, and plays WAV, FLAC and MP3. Playback runs without FFmpeg. We use it to generate test inputs and compare outputs.

**Help verify one small part.** Can an MP4 parser safely advance past a box when the file itself supplies its length? Follow [the contract](verified/mp4_box/src/lib.rt) into [the caller](src/isobmff.rs#L22-L37) and [share a proof sketch](https://github.com/feiwell/RattlePlayer/issues/2). English and Chinese are welcome.

![Playing Twilight with HEVC Main 10, Chinese subtitles, a live timeline and the playlist](docs/showcase/playback.gif)

*Twilight · 8 seconds of muted playback captured from the desktop renderer at 12 fps. The source runs at 24 fps.*

## Try it on Windows

> **Experimental build.** The performance release skips formal proof checks. Use only trusted local files in a controlled environment.

1. Check for Windows x64, an x86-64-v3 CPU, .NET Framework 4.x, a default audio device and WSL2 with a distribution named **Ubuntu**. Run `wsl -l -v` to check the distribution.
2. Download the [Windows x64 + WSL2 ZIP](https://github.com/feiwell/RattlePlayer/releases/download/v0.12.0/RattlePlayer-Performance-0.12-Windows-x64-WSL2.zip) and [checksum](https://github.com/feiwell/RattlePlayer/releases/download/v0.12.0/SHA256SUMS.txt). Extract the whole archive to a local drive accessible from WSL. Open `RattlePlayer.exe`.
3. Press **Ctrl+O**, choose the included `Twilight-10-Tracks.mkv` and press **Space**. Use **A** to switch audio tracks and **T** to change subtitles. The current interface is in Chinese.

## Contribute a test or proof

| Start with | First contribution |
| --- | --- |
| [#1 · Frame cache](https://github.com/feiwell/RattlePlayer/issues/1) | Add a Rust test for two frames with the same timestamp. No Rattle toolchain required. |
| [#2 · MP4 bounds](https://github.com/feiwell/RattlePlayer/issues/2) | Show why the parser can read a tag and move to the next box. A written argument is welcome. |
| [#3 · Benchmarks](https://github.com/feiwell/RattlePlayer/issues/3) | Repeat a software decode comparison on a different CPU. |

From the repository root, with Python 3 and stable Rust on PATH, run the same compatibility suite used by [GitHub Actions](.github/workflows/core.yml).

```sh
python -B tests/check.py
```

The [test adapter](tests/rust_host.py) compiles shared code with rustc and strips proof annotations. For a Rattle build, see [the WSL setup](#本机-wsl2-环境ubuntu-x86-64) and [contributor guide](CONTRIBUTING.md).

## Verification progress

| Scope | Current evidence |
| --- | --- |
| Local contracts | [22 libraries](docs/VERIFICATION.md) have specifications and AnTT proof sources. Earlier checks include [MP4 box bounds](verified/mp4_box/README.md), [frame allocation](verified/frame_layout/README.md) and [PCM gain](verified/pcm_gain/README.md). |
| Optimized decoder | [Default build](BUILD.bazel) uses `proved = False`. Parallel decoding and prefetch have regression tests. Proof work remains open. |
| Whole player | No end-to-end correctness or safety proof. The [verification map](docs/VERIFICATION.md) distinguishes each local claim from the remaining work. |

## Software decoding vs FFmpeg

On these three clips RattlePlayer returned the first raw frame sooner. FFmpeg delivered more frames per second over the full run. Both measurements include startup, demux, decode and pipe transfer. Neither includes display refresh.

![RattlePlayer vs FFmpeg 9.1 on three clips. For 1080p H.264 the first frame took 11.17 vs 29.45 ms, and throughput was 207.87 vs 566.22 fps.](docs/showcase/benchmarks.svg)

On a 60-second stereo signal at 44.1 kHz, MP3 file conversion to 48 kHz PCM took **46.16 ms** for RattlePlayer and **70.20 ms** for FFmpeg. RattlePlayer consumed more CPU time on that run. Thread budgets and resampling filters differ. See [all samples, CPU costs and reproduction commands](docs/PERFORMANCE.md).

## How playback works

![Rattle indexes tracks in WSL2 and sends video and PCM to Windows. The waveOut clock drives frame presentation.](docs/showcase/architecture.svg)

Trace a frame through [MP4 indexing](src/isobmff.rs), [HEVC reconstruction](src/hevc.rs), [display ordering](src/video.rs) and [Windows transport](desktop/transport.py). The desktop uses NumPy and Pillow for presentation and supports embedded text tracks and external SRT / ASS subtitles.

[Logo](docs/showcase/logo.svg) · [License](LICENSE) · [Third-party notices](NOTICE) · [Development log](docs/PROJECT.md)

## 中文介绍

[下载 0.12 公开版](https://github.com/feiwell/RattlePlayer/releases/tag/v0.12.0) · [验证进度](docs/VERIFICATION.md) · [参与贡献](CONTRIBUTING.md) · [中文讨论](https://github.com/feiwell/RattlePlayer/discussions)

欢迎从一个测试或一段推导开始。想试试 Rust，可以给[相同时间戳的两帧画面](https://github.com/feiwell/RattlePlayer/issues/1)写测试。想参与证明，可以看 [MP4 盒长度如何约束解析器](https://github.com/feiwell/RattlePlayer/issues/2)。当前性能版跳过证明，请只在受控环境使用可信样本。

RattlePlayer 支持本地 WAV / FLAC / MP3、部分 H.264 和 H.265 的 MKV、MP4 及独立帧视频，支持 MKV 多音轨、内嵌文本及 SRT / ASS 外挂字幕。Rattle 核心负责容器解析、AVC / HEVC 与音频解码、定位和重采样。Windows 桌面使用 Pillow 处理 JPEG / PNG，并用 NumPy 和 Pillow 转换和显示画面，使用 waveOut 输出 PCM。播放时不调用 FFmpeg、OpenCV、MPV 或 VLC；核心仍在 WSL2 运行。

## Windows 桌面版

**性能测试版 0.12** 使用免证明的 Rattle 优化核心。请在受控环境使用可信本地文件。播放时无需安装 FFmpeg。实测结果和测试口径见[性能记录](docs/PERFORMANCE.md)。

完整解压 `RattlePlayer-Performance-0.12-Windows-x64-WSL2.zip` 后打开 `RattlePlayer/RattlePlayer.exe`。不要单独复制 EXE。运行需要 Windows x64、.NET Framework 4.x、WSL2 Ubuntu、支持 x86-64-v3 指令集的处理器和默认音频设备。包内含隔离的 Python/Tk、Pillow、NumPy 及编译好的核心。旧版保留在本机 `build/HEVC-0.11-x64`。见[便携版说明](docs/PORTABLE.md)。

- **对比色彩**。把同目录的 `Color-PQ.mp4` 和 `Color-HLG.mkv` 一起拖入窗口，按 `N` 切换。两段无声测试片解码后的码值相同。看格式行的 `PQ → SDR` 或 `HLG → SDR`，对比中间一排灰阶。
- **试播多音轨和字幕**。打开 `Twilight-10-Tracks.mkv`，按空格开始，按 `A` 切换 AAC、AC-3 和 PCM，按 `T` 切换中英文字幕。

**源码版**：双击 [RattlePlayer.pyw](RattlePlayer.pyw)，或在 `D:\RattlePlayer` 执行 `python RattlePlayer.pyw`。本机已有带 Tk 的 Windows Python、Pillow 和 NumPy。更改核心后先运行 `wsl -d Ubuntu -e bash scripts/wsl.sh test`。源码版如需切回 WSLg 音频，可在当前 PowerShell 运行 `$env:RATTLEPLAYER_AUDIO='wsl'; python RattlePlayer.pyw`，关闭该终端不保留设置。终端版依旧用 `pacat`。

1. 点击「添加媒体」、按 `Ctrl+O` 或从资源管理器拖入本地盘符下的视频及 WAV、FLAC、MP3 文件。也可执行 `python RattlePlayer.pyw "build\Twilight.avi"`。空列表首次导入后默认暂停，初始音量 65%。
2. 点击底部播放键或按空格开始。点击其他曲目会直接播放；悬停曲目后点 × 移出队列，不删除磁盘文件。普通启动会恢复上次队列、当前曲目和断点，并保持暂停。带文件路径启动会使用指定文件作为新队列。
3. 拖动进度条，松开后从目标位置附近的重采样相位边界恢复。音量条按 1% 设置。方向键用于快进、快退和音量；`M` 静音，`P/N` 切歌，`R` 切换循环，`S` 随机，`0–9` 按比例定位。

音频模式显示 Rattle 已输出的进度，频谱取自最新双声道 PCM，暂停时衰减。优先读取 WAV 内常见 LIST/INFO 或 ID3v2.3/2.4 标签和内嵌 JPEG/PNG，也可放置同目录 `cover` 或 `folder` 命名的 JPG、JPEG、PNG。找不到封面时使用内置山景。所有处理均在本地进行。

### 视频播放范围

点击画面或按空格暂停/继续，`F` 或画面上方的全屏按钮切换全屏，`Esc` 返回。全屏播放时控件闲置 2.5 秒后隐藏。拖动进度条松开后定位，支持暂停看帧、迷你画面、音视频混合队列、历史和断点恢复。终端命令仍只处理音频。

| 封装 | 支持的画面 | 音轨 |
| --- | --- | --- |
| 单段 AVI 1.0 | 独立 MJPEG 帧或未压缩 24 位 BGR（含倒置行） | 无或 PCM16LE |
| 非分片 MOV / MP4 / M4V | `avc1` H.264、`hvc1` / `hev1` H.265 子集、独立 JPEG、PNG；`mp4v` 只接受描述符明确标记 JPEG 的流 | 无、`sowt` PCM16LE 或 `mp4a` AAC-LC 单/双声道 |
| 本地单 Segment MKV | 一条 `V_MPEG4/ISO/AVC` 或 `V_MPEGH/ISO/HEVC` 视频轨 | 无或可切换的连续音轨：单/双声道 AAC-LC、PCM16LE，或 AC-3（含 5.1 下混） |

**扩展名不能保证兼容性。** 两种视频编码都要求逐行 4:2:0 和默认平坦缩放列表。H.264 限 8 位，H.265 支持 8 位和 10 位。

**画面与色彩**。桌面按 AVC 和 HEVC 码流标记确定有限或全范围、BT.601、BT.709 和 BT.2020 非恒定亮度矩阵，缺失字段可由支持的 MP4 `colr` 或 MKV `Colour` 补全。没有标记时使用有限范围 BT.601。PQ 和 HLG 使用固定曲线映射到 RGB8 SDR。支持显示比例和裁切，暂未提供原生 HDR 或 10 位显示输出。详见[色彩转换与限制](docs/HEVC.md#色彩转换与限制)。

- [H.265 / HEVC](docs/HEVC.md)：Main / Main 10 子集，单层，独立切片须按完整 CTU 行排列，支持 I/P/B、短期多参考、B 帧金字塔、加权预测、部分 CRA 开放 GOP、显示重排、WPP 行同步、时间运动预测、去块和 SAO。不支持 12 位、长期参考、瓦片或依赖切片。
- [H.264 / AVC](docs/AVC-AAC.md)：Baseline / Main / High 子集，支持一帧多个按宏块顺序排列的同类切片、CABAC、CAVLC、I/P/B、短期多参考、加权预测、High 8×8 和显示重排。不支持乱序切片、FMO 或长期参考。
- [音轨和字幕](docs/MKV.md)：AAC-LC 仅限容器内 1024 点单/双声道；AC-3 仅在 MKV 中支持 32、44.1、48 kHz。不支持独立 AAC / AC-3、HE-AAC、普通 MPEG-4 Part 2、E-AC-3、DTS、Opus 或复杂编辑。

上限 4096×2160、单帧 32 MiB、50 万幅画面、50 万个音频块；这些是解析限制，不是流畅度保证。采样率见下文。以视频长度为准，过长音轨截断，过短补零。默认 Windows 音频模式按设备已播放采样位置选帧；无音轨及开发版 WSL 音频路径按单调时钟选帧，赶不上时跳过过期帧。

`python scripts/video_demo.py` 生成本地原创样片《暮色航线》`build/Twilight.avi`，8 秒、800×450、24 fps、48 kHz 单声道。每个整秒有船灯闪光和轻提示音，供手动核对同步。`python tests/video_test.py -v` 用静音数据测试画面、定位和桌面切换。

### 音轨与字幕

在普通窗口或全屏点击「音轨与字幕」选择 MKV 音轨和字幕。音轨切换会重新打开播放核心，可能短暂停顿；保留当前时间附近的位置、音量、静音和暂停状态。断点仍按默认音轨的时间基保存，重新打开时使用默认音轨。AC-3 5.1 会下混至立体声，非 5.1 直通，不混入 LFE，也不应用对白归一化或动态范围压缩。

把 `影片.srt` 或 `影片.ass` 与 `影片.mkv` 放在同一目录，也适用于其他支持的视频格式。自动选择可用的同名 SRT，其次 ASS，没有外挂时尝试带默认标志的 MKV UTF-8 / ASS 文本轨。只显示文本，不支持图形字幕、ASS 特效、字体、定位或绘图。

| 操作 | 方式 |
| --- | --- |
| 切换 MKV 音轨 | `A` 循环，或从菜单按轨号、语言、编码选择 |
| 切换字幕轨 | `T` 循环选择内嵌轨及当前外挂字幕 |
| 显示 / 隐藏 | 点击 `CC` 或按 `V`；尚未加载时会打开字幕选择框 |
| 选择 / 更换 | 按 `Ctrl+T`，点击 `CC` 旁的文件夹，或将一份字幕单独拖入播放器 |
| 同时导入 | 一份视频和一份字幕可一起拖入，不必同名；批量添加时使用同目录同名字幕 |

窗口与全屏显示字幕，迷你模式隐藏。暂停和定位时以当前实际播放位置为准。每份字幕最多 4 MiB、5 万条，推荐 UTF-8；带 BOM 的 UTF-16 也可用，无 BOM 且 UTF-8 解码失败时尝试 GB18030。手动关联不写入播放记录，清空列表或退出后失效。

### 迷你模式和播放记录

| 操作 | 快捷键 | 说明 |
| --- | --- | --- |
| 迷你模式 | `Ctrl+M` | 也可以点击播放状态旁的小窗图标。保留封面、切歌、播放、静音、音量和进度；点击封面可添加文件 |
| 最近播放 | `Ctrl+H` | 按文件路径去重，保留最近 50 首。点击曲目从断点继续播放，已播完的曲目从头开始 |
| 播放列表 | `Ctrl+L` | 退出迷你模式并切回当前队列 |
| 返回 | `Esc` | 从迷你模式返回大窗，或从最近播放返回列表 |

以上快捷键只在播放器窗口内生效。选择「清空历史」只清除最近播放，当前队列和当前断点仍保留。要清除已保存的曲目路径，请同时清空播放列表和历史。两者都不会删除音乐文件。

桌面版在 `%LOCALAPPDATA%\RattlePlayer\session.json` 保存音量、静音、循环/随机、队列顺序（最多 2000 项）、路径、标题、文件大小、修改时间及播放帧位置，不保存音频和封面。状态变化后约 5 秒保存一次，正常退出时再保存。文件丢失时跳过，大小、修改时间或采样率不一致时不使用旧断点。多实例同时打开时，最后一次保存会覆盖之前的记录。

桌面复测：`python -m unittest discover -s tests -p "*_test.py" -v`。集成测试使用临时目录和静音 WAV、FLAC、MP3，需要 Windows 默认音频设备和 WSL2 Ubuntu，不读写真实播放记录。`python tests/desktop_test.py --preview` 用示例信息和合成频谱生成标准、紧凑、空列表、最近播放和迷你窗口离屏预览，不播放声音。

### 本机重新打包

```powershell
wsl -d Ubuntu -e bash scripts/wsl.sh test
python scripts/portable.py
```

打包脚本适用于本机 Windows x64 CPython 3.14 + 内置 Tcl/Tk 9 的安装布局，使用 .NET Framework 的 `csc.exe`。仅复制指定运行文件，核对 WSL 构建副本与源码一致，不下载依赖。每次输出在新的 `build/portable-*/` 目录，先检查原目录，再解压到带中文和空格的临时路径检查。以命令末尾的 `Verified:` 路径为准，旧包不会自动更新。

## 交互播放

以下是终端版操作，不是桌面版启动流程。

在本机 `D:\RattlePlayer` 目录用 PowerShell 运行。先构建测试，再选单文件或播放列表命令，替换成自己的可信 WAV、FLAC 或 MP3 路径。初始为原音量，建议先调低设备音量。

```powershell
wsl -d Ubuntu -e bash scripts/wsl.sh test
wsl -d Ubuntu -e bash scripts/wsl.sh control "/mnt/d/music/sample.wav"
wsl -d Ubuntu -e bash scripts/wsl.sh control "/mnt/d/music/第一首.mp3" "/mnt/d/music/第二首.flac"
```

| 按键（无需回车） | 功能 |
| --- | --- |
| 空格 | 暂停 / 继续。暂停时也可以调音量和定位 |
| ↑ / ↓ 或 `+` / `-` | 每次增减 5 个百分点，范围 0–100%，不更改系统音量 |
| `M` | 静音 / 取消静音，保留音量设置，进度继续走 |
| ← / → 或 `A` / `D` | 后退 / 前进 5 秒，越过末尾按当前播放模式处理 |
| `0`–`9` | 跳到 0%–90%，例如 `5` 跳到一半，`0` 回到开头 |
| `P` / `N` | 上一首 / 下一首，首尾可循环切换，单曲循环时也能手动切歌 |
| `R` | 依次切换：播完停止（默认）→ 列表循环 → 单曲循环 |
| `S` | 开关随机播放，保留当前曲和历史，仅重排后续曲目 |
| `Q` | 退出 |

切歌保留音量、静音和暂停状态。每首重新启动 Rattle 核心，不保证无缝衔接。遇到不可读取或不支持的文件会停止队列。

交互模式需要真实终端和可定位的本地文件。进度显示的是核心已输出的位置，不是声卡实测位置；暂停或跳转后，设备中已缓存的声音可能短暂延续。非交互播放仍用 `play`。

## 音频核心

- 输入：RIFF/WAVE 单声道或双声道。支持无符号 8 位、有符号 16/24/32 位小端 PCM（格式码 1）及 32 位 IEEE 浮点（格式码 3）。浮点超出 ±1 时限幅，拒绝 NaN 和无穷值。
- 支持的采样率（kHz）：8、11.025、12、16、22.05、24、32、44.1、48、88.2、96。
- 支持部分 WAVE_FORMAT_EXTENSIBLE：仅 PCM 或 IEEE 浮点子格式，有效位数等于容器位数，声道掩码为 0、单声道中置或双声道前左/前右。不支持压缩 WAV、环绕声或 RF64。
- 48 kHz 不重采样。其他采样率使用 64 抽头 Blackman 窗 sinc 多相滤波，输出 `ceil(输入帧数 × 48000 / 输入采样率)` 帧。高位深输入在滤波后舍入、限幅到 16 位，**不是原位深输出**。
- 输出：48 kHz、双声道、S16LE。只处理首个 data 块，按块流式输出；输入若中途截断，可能已经写出前面完整的块。失败返回 1。
- `src/main.rt` 是 Rattle 入口，`src/wave.rs`、`src/audio.rs` 和 `src/control.rs` 使用官方支持的 Rattle Rust 方言，不需要 Cargo。`tests/host.rs` 仅用于兼容性测试，不参与 Rattle 构建。
- 无参数时程序从标准输入读 WAV、原生 FLAC 或 MP3，标准输出只含裸 PCM。`--file 路径` 从本地文件读取并输出相同的裸 PCM。`--control` 模式由核心打开单个文件并处理按键命令，输出带状态头的数据。`scripts/terminal.py` 负责终端、播放列表、按播放节奏取块和剥离状态头。`pacat` 只接收裸 PCM，不解析输入格式。

### MP3（MPEG-1 Layer III）

- 支持 32、44.1、48 kHz，标准 32–320 kbps 帧，固定 / 可变码率，单声道、普通双声道、双单声道和中侧联合立体声（M/S）。核心会检查带 CRC 的帧头和边信息；CRC 不覆盖主音频数据。输出仍为 48 kHz 双声道 S16LE。
- 桌面读取常见 ID3v2.2–2.4 标题、艺术家、专辑、封面以及 ID3v1 回退信息，显示平均码率。识别首帧 Xing/Info，按有效的 LAME、Lavc 或 Lavf 延迟和填充字段裁剪首尾；不保证跨曲无缝。
- 单文件上限 128 MiB。播放前扫描帧头建立索引，文件模式使用 64 KiB 读取窗口；标准输入的 MP3 会先缓存完整压缩数据，不适合直播流。暂不支持 MPEG-2/2.5、自由码率、强度立体声、额外尾部标签或中途改变采样率和声道数。
- `wsl -d Ubuntu -e bash scripts/wsl.sh mp3-interop` 仅对本地合成信号使用 LAME 编码及 mpg123 参考解码，不外放；两者均不参与播放器运行。见[合成窗来源](docs/MP3-WINDOW.md)和[解码实现与复测记录](docs/PROJECT.md#mp3-解码)。

### 原生 FLAC

- `src/flac.rs` 处理以 `fLaC` 开头的单声道或双声道流，支持上面的 11 种采样率和 4–32 位整数。需要已知总帧数（1 至 4,294,967,295）；元数据含文件标记不超过 64 MiB、最多 4096 块，不支持 Ogg FLAC 或前置 ID3。校验帧头 CRC8 和帧 CRC16，不核对整轨 MD5。
- 桌面版可读取 Vorbis 注释及内嵌封面。拖动进度条时，核心在文件中的定位表或已缓存的索引中二分查找，再解码到目标位置。没有索引时，第一次远距离跳转可能较慢。输出仍为 48 kHz 双声道 S16LE。
- 在 `test` 后执行 `wsl -d Ubuntu -e bash scripts/wsl.sh flac-interop`，以独立编码的合成数据检查顺序解码与暂停跳转，还会检查密集索引。该可选测试使用本地 libFLAC **编码**，播放器本身不依赖它解码，不外放。

## 当前验证状态

WSL2 Ubuntu 已从官方源码自举 Rattle。Stage 4、Stage 5 与最终编译器逐字节一致，编译器 SHA-256 为 `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`。自举一致不等于编译器本身经过形式化验证。

按项目当前的性能优化方向，默认构建 `//:rattleplayer` 使用 `proved = False`、O3、全程序优化与 SIMD。源码版播放、计时和打包都使用这个目标。每次修改核心后请先跑 `test`。`build-status` 检查源码、回归输入和实测 ELF 的对应关系，打包及基准也会检查。手工目标 `//:rattleplayer.checked` 保留供以后按需恢复，当前没有运行它。原有形式化结果不覆盖新的并行路径。详细记录见[验证记录](docs/PROJECT.md#验证记录)。

在项目目录运行兼容测试（Python 3 + rustc）：

```powershell
python tests/check.py
```

## 本机 WSL2 环境（Ubuntu，x86-64）

播放器源代码留在 D 盘。Windows 无法检出官方源码里的 `con.rs`，因此构建使用 Ubuntu 的 `$HOME/.local/share/rattleplayer`（本机默认 WSL 用户为 root），**不要使用 D 盘 vendor 下不完整的检出**。`upstream` 是 Linux 上完整的官方仓库，版本为 `3237c1496bb7566637d2bacf51c67d8c984d4e56`；`player` 是可重新生成的构建副本。请在 D 盘修改源代码，不要直接改构建副本。

在项目目录打开 PowerShell：

```powershell
wsl -d Ubuntu -e bash scripts/wsl.sh status     # 版本、音频设备和编译阶段
wsl -d Ubuntu -e bash scripts/wsl.sh host-test  # Rust 兼容性测试，不需要 Rattle 编译器
wsl -d Ubuntu -e bash scripts/wsl.sh analyze    # Bazel 仅分析依赖
wsl -d Ubuntu -e bash scripts/wsl.sh test       # 构建免证明性能版并运行核心回归
wsl -d Ubuntu -e bash scripts/wsl.sh build-status
wsl -d Ubuntu -e bash scripts/wsl.sh bench-audio --seconds 1 60 --rounds 5
wsl -d Ubuntu -e bash scripts/wsl.sh bench-video --look-ahead --rounds 5 tests/fixtures/hevc-wpp/rows10.mp4
wsl -d Ubuntu -e bash scripts/wsl.sh tone       # 手动试听：左 0.4 秒、停 0.2 秒、右 0.4 秒
wsl -d Ubuntu -e bash scripts/wsl.sh play /mnt/d/music/sample.wav
```

`tone` 会用 Python 生成 44.1 kHz、440 Hz 的低幅度测试 WAV，经过与 `play` 相同的 Rattle 播放器和音频输出。请先调低系统音量；`test` 不会外放。

`status` 会显示编译器位置或自举进程和日志进度。WSL 工具目录中的 `bootstrap.log` 是自举记录，`upstream/rattle/build/rattle` 是编译器，`player/bazel-bin/rattleplayer` 是测试过的播放器。修改 D 盘项目后先运行 `test` 再 `control`、`play` 或 `tone`；工具依赖可用 `bash scripts/wsl.sh tools` 单独复测。无需重复运行官方 `bootstrap.sh`，它会先清空中间阶段。

依赖使用专属目录，包含 Rust nightly-2026-08-15、musl 目标、GCC 13、Python 3、Bazelisk 和 Bazel 9.3.1。脚本只激活当前进程的环境，不需要改全局 Git 代理。当前 WSL 可见约 15 GiB 内存，低于上游自举建议的 32 GiB，首轮并发限制为 `JOBS=2`、`CARGO_BUILD_JOBS=3`。

参考 [官方构建说明](https://github.com/anthropics/rattle/blob/main/rattle/README.md) 和 [语言指南](https://github.com/anthropics/rattle/blob/main/rattle/docs/GUIDE.md)。官方研究预览版未经过安全审计，请仅用可信样本做实验。
