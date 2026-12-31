RattlePlayer 0.12 · Windows x64 / WSL2 性能测试版
================================================

本包使用免证明的 Rattle 优化构建，仅用于受控环境里的可信本地样片。
核心文件的 SHA-256 见 licenses/versions.txt。回归测试不提供安全保证。
请把整个压缩包解压到本地磁盘，打开 RattlePlayer 文件夹，双击 RattlePlayer.exe。
不要在压缩包内运行，也不要单独移动 EXE。runtime 目录包含界面、Python 和播放核心。

运行需要支持 x86-64-v3（含 AVX2）的处理器、Windows x64、.NET Framework 4.x、
WSL2 中已安装且可用的 Ubuntu（名称为 Ubuntu）、
Windows 默认音频输出设备、微软雅黑和 Segoe UI。程序与媒体文件需在 Ubuntu 可通过
/mnt/c、/mnt/d 等默认路径读取的本地磁盘上。可用 wsl -l -v 确认发行版名称和版本。
不需要系统 Python、Bazel、Rattle 编译器、WSLg 音频或 pacat。不会自动安装任何软件。

色彩试播可将 Color-PQ.mp4 和 Color-HLG.mkv 一起拖入窗口，按 N 切换。
两段视频各 3 秒，无声。原始 10 位码值相同，格式行分别显示 PQ → SDR 和 HLG → SDR。
可对比中间一排灰阶的亮度变化。下方白色短条移动时表示正在播放。
桌面按 AVC 或 HEVC 码流标记选择有限或全范围、BT.601、BT.709 或 BT.2020 非恒定亮度矩阵。
缺少的字段可由支持的 MP4 或 MKV 色彩标记补充。均缺失时按有限范围 BT.601 显示。
PQ 和 HLG 会转为 8 位 SDR 预览，使用固定色调映射，不能输出原生 HDR。

多轨试播可将同目录 Twilight-10-Tracks.mkv 拖到 RattlePlayer.exe 上，或打开窗口后点击「添加媒体」。
点击「音轨与字幕」或按 A 切音轨、T 切字幕；建议先降低音量。测试片带三条辨别音轨用的信号：
AAC 原声船灯、AC-3 左右不同频率的提示音、44.1 kHz PCM 单声道延后提示音，并含中英文文本字幕。
切换音轨时会重新打开核心，可能短暂停顿；保留时间位置、暂停、静音和音量。重开视频回到默认音轨。
此样片为 H.265 Main 10，192 帧中有 144 个 B 帧。Twilight-10.mp4 是同画面配单条 AAC 音轨的版本。
0.9 的 Twilight-B-Tracks.mkv 和 Twilight-B.mp4 为 8 位 HEVC B 帧样片。
保留 0.8 的单参考 I/P 样片 Twilight-HEVC-Tracks.mkv 与 Twilight-HEVC.mp4。
旧版 Twilight-Tracks.mkv 为 H.264 High 多轨样片。另附 Twilight-MKV.mkv、Twilight-Slices.mp4、
Twilight-High.mp4（单切片 High）、Twilight.mp4（Baseline）和 Twilight.avi（MJPEG + PCM）。
按空格播放，单击画面暂停/继续，F 切换全屏，Esc 返回。拖动进度条，松开后定位。
样片《暮色航线》共 8 秒，24 fps。每秒船灯亮起时有一声轻音，建议先降低音量。

字幕：优先加载同目录同名的 .srt 或 .ass（优先 SRT），否则读取 MKV 默认 UTF-8 / ASS 文本轨。
旧版 Twilight-MKV.mkv 有同名外挂 Twilight-MKV.srt；所有 Tracks 样片均不需要外挂文件。
按 V 或点 CC 开关字幕。按 Ctrl+T、点 CC 旁的文件夹，或把 Twilight-English.ass 拖入播放器换英文。
字幕只在普通和全屏视频画面显示，迷你模式隐藏。ASS 仅显示对白文本，不执行特效、字体或绘图。
推荐 UTF-8；也支持带 BOM 的 UTF-16，非 UTF-8 时尝试 GB18030。每份字幕不超过 4 MiB、5 万条。
手选字幕只在这次使用中关联，不改动原视频，退出后不保存字幕选择。

支持部分非分片 MP4/MOV/M4V：H.264 Baseline / Main / High 的 8 位逐行 4:2:0 子集，
每帧一个或多个按宏块顺序排列的同类切片、CAVLC / CABAC、I/P/B、短期多参考及默认平坦量化矩阵；也可用独立
JPEG / PNG 帧。可无声，或配单/双声道 AAC-LC、sowt PCM16LE。
仍支持单段 AVI 的 MJPEG / RGB24 和可选 PCM16LE。JPEG 和 PNG 由 Pillow 解码。
部分 H.265 / HEVC：MP4 的 hvc1、hev1 或 MKV 的 V_MPEGH/ISO/HEVC，8 或 10 位逐行 4:2:0，
单层，支持按完整 CTU 行分隔的独立切片、I/P/B、B 帧金字塔、短期多参考、加权预测和部分开放 GOP。
满足尺寸和分块条件的单切片 WPP 视频可并行解码。长关键帧间隔或跨开放 GOP 回跳可能增加等待。
不支持原生 HDR 显示、长期参考、瓦片、依赖切片或动态参数变更。
画面落后时，播放器会跳过过期画面来跟随音频。不同电脑和素材的 4K 流畅度会有差异。
本地单段 MKV 支持一条上述 H.264 或 H.265 视频轨，可无音轨，或选择连续的 AAC-LC / PCM16LE 单双声道及
标准 AC-3（32/44.1/48 kHz，最多 5.1，下混到立体声，不混入 LFE，不应用对白归一化或动态范围压缩）。
不支持 E-AC-3、DTS、Opus、HE-AAC、独立 AAC / AC-3 文件、图形字幕、
乱序或混合类型切片、隔行、H.264 10 位、H.265 12 位、自定义量化矩阵或长期参考。
许多手机、相机和网站生成的 MP4 不在范围内。文件能导入不代表每帧均可解码。
音频支持 WAV、原生 FLAC 或 MPEG-1 Layer III MP3。空列表首次导入默认暂停。
Ctrl+O 添加，Ctrl+M 迷你模式，Ctrl+H 历史，Ctrl+L 列表，方向键快进/快退/音量，
M 静音，P/N 切歌，R 切换循环，S 随机。播放记录保存在 %LOCALAPPDATA%\RattlePlayer，
与源码版共享；清空列表和历史不会删除音频文件。仅使用可信文件。

播放由包内 Rattle Linux x86-64 核心负责，Windows waveOut 只接收 48 kHz 双声道 16 位 PCM。
不支持 Ogg FLAC、未知总长度的 FLAC、MPEG-2/2.5、强度立体声或超过 128 MiB 的 MP3。
这是本机开发测试包，未签名，不是独立于 WSL 的原生解码器。依赖声明请见 licenses。
MP3 哈夫曼数值表来源：CC0 minimp3 928adbca79502dbeb4cd6dc8194c31c36228e221。
AAC 数值表来源：Ittiam libxaac (Apache-2.0)，见 licenses/AAC-TABLES.md 和 licenses/Rattle/LICENSE。
CABAC 数值表来源和 BSD 许可见 licenses/CABAC.md。播放不调用 OpenH264 或 FFmpeg。
AC-3 位分配数表来源见 licenses/AC3-TABLES.md。
HEVC 标准初始化数表转录及 BSD 许可见 licenses/HEVC-TABLES.md。播放不调用 x265 或 HM。

静音自检（在解压目录打开 PowerShell）：
  $p = Start-Process .\RattlePlayer.exe -ArgumentList '--self-test' -WindowStyle Hidden -PassThru -Wait
  $p.ExitCode
返回 0 表示打包环境、隐藏窗口、静音定位、换轨、字幕、PQ / HLG 灰阶及并行 AVC / HEVC 样片检查通过。
自检不读取播放历史。若运行失败，请先检查 Ubuntu、本地磁盘挂载及 Windows 默认输出设备。
