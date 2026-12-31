# 0.12 · 非分片 MP4 中的 AVC 与 AAC-LC

## 播放路径

播放器没有启动 FFmpeg、OpenCV、硬件解码器或现成媒体内核。`src/isobmff.rs` 在原有采样表基础上读取 `avc1` 的 `avcC`、`stss` 的同步样本号、`mp4a` 的 `esds` 和 AudioSpecificConfig。视频支持 `ctts` v0/v1 和与首帧偏移匹配的单段等速编辑；首个解码画面必须是最早显示的画面。音频可用一段速率为 1 的编辑列表去掉编码器前置延迟并裁剪末尾。不支持分片、多个同类音视频轨道或多段编辑。

`--probe` 和 `--video` 的头仍是 `<4sIIIIIIQQ`。`RPV1` 表示原有 PCM 或无声轨；`RPV2` 表示 AAC。视频编码 5 表示 AVC。两个 Rattle 工作进程分别处理音频时钟与 AVC 参考链。

1. `--video FILE` 仍然返回带时间戳的索引和原有控制包。`src/video.rs` 按 AAC access unit 解码 1024 帧，随机定位时从目标前至多两个包重建叠加窗历史。与 PCM 路径共用 Q31 滤波和 S16LE 输出，超过画面时长截断，不足补零。
2. `--frames FILE` 接收零基小端 u32 显示帧号，`0xffffffff` 退出。每次返回 `<II>` 命令和字节数，随后是 SPS 裁剪后的 I420 平面。第 30 位可请求在回传时提前解码一幅图，回跳或跨同步点时由参考链重建。长关键帧间隔会增加定位耗时。
3. 桌面端按设备已播放采样位置和时间戳选帧，按照 VUI 和容器提供的色彩与几何信息显示。无色彩标记时按有限范围 BT.601 转换。单独的帧管道串行读写，最多预取四张画面，预取载荷合计不超过 24 MiB。当前帧、传输中已被放弃的帧和 RGB 图像另计。暂停时停止预取，已发出的请求由原线程读完。

总宏块数达到 3000 且一帧含 2–4 个从行首开始的切片时，多个任务可读同一组不可变参考图像。各切片先独立重建并计算内部去块强度，汇合后按宏块顺序处理像素，单独处理切片首行的跨片依赖。任一切片出错时整幅图不提交。其他受支持的切片布局保留串行路径。

## 范围和实现

- `src/avc.rs`：profile_idc 66、77 或 100，单组 SPS/PPS、8 位 4:2:0、逐行、短期参考、POC 类型 0/2。`src/cavlc.rs` 和 `src/cabac.rs` / `src/syntax.rs` 分别处理两种熵编码。CABAC 标准数字表见[来源及许可](CABAC.md)。`src/intra.rs` 和 `src/high.rs` 处理 4×4、8×8、16×16 预测及反变换，`src/deblock.rs` 使用跨列表的实际图像 ID 判断滤波强度。仅允许默认平坦缩放矩阵、相同的 Cb/Cr 偏移，无隔行、FMO 或自定义量化。容器扫描不保证每个样本都能解码。
- `src/dpb.rs` 管理短参考队列、滑动窗口、列表重排与加权，`src/inter.rs` 解码 P 和 B 分区、空间/时间直接预测与双向运动补偿。最多 16 个短参考，宏块数乘（参考数 + 1）不超过 350000；未支持长期参考或通用 MMCO。`src/video.rs` 分开保存 DTS 顺序与 PTS 排列，按显示号提供图像，优先缓存尚未显示且离播放位置最近的图像，最多 18 张、64 MiB。当前和下一次回复的缓冲区另计。请求跳到未缓存的旧帧时从同步点重建。
- `src/aac.rs`：AAC-LC，一条 SCE 或 CPE，1024 点长窗或 8 个 128 点短窗。频谱码本、比例因子、脉冲、M/S、强度立体声、TNS 与 PNS。PNS 按压缩包确定噪声种子以便跳转后重现，不承诺与其他实现的噪声序列相同。`src/aac_synth.rs` 使用 FFT 加速 IMDCT，正弦/KBD 窗和跨包叠加。数值表及许可见 [AAC-TABLES.md](AAC-TABLES.md)。不支持 960 点、PCE、HE-AAC/SBR、多声道或裸 ADTS 播放。
- 默认验证覆盖本地小分辨率样本。WSL 的帧传输成本和 CPU 负载会随分辨率增加；没有对长片、任意码率、1080p 或 4K 作实时性保证。仅用可信文件。

## 0.5 多切片与连续播放复测

H.264 切片是**一幅画面的编码分区**，与 MP4 文件分片无关。每个 MP4 样本承载一幅完整画面，允许一个或多个同类型 I、P 或 B 切片。`first_mb_in_slice` 从 0 严格递增，切片可从宏块行中间开始。使用下一片的起点或帧尾作为上界，并独立检查 CAVLC 尾位、跳过计数或 CABAC 终止标志。拒绝乱序、混合类型、缺失宏块和不一致的帧号、IDR 标识、POC 或参考标记结果。

各片重置 QP 和熵状态；帧内邻居、运动预测及非零系数计数不能跨片。只在整帧解码完成后按宏块光栅顺序去块，按当前片的偏移和 `disable_deblocking_filter_idc` 选择正常滤波、完全禁用或仅禁跨片滤波。完整画面只提交一次参考队列。High 的 CAVLC 允许扩展 `level_prefix`，系数限制为有符号 16 位；Baseline/Main 仍限制前缀不超过 15。

默认回归另有 6 个固定多切片样本，每帧 2、3、5、9 或 60 片，覆盖整行、跨行、单宏块切片、切片线程编码以及 High 的 `level_prefix=16`。检查 144 帧摘要、72 次跳转、3 个独立参考滤波变体和 9 个异常样本。`Twilight-Slices.mp4` 为另一份 480×270、24 fps、8 秒测试片，与单片版使用相同原始画面，x264 High medium 参数为 `threads=1:slices=4:keyint=24:scenecut=0`，每幅 4 片。独立工具只用于制作和对照测试数据。

```powershell
python tests/profile_interop.py --slices --generate --encoder $encoder --reference $ffmpeg --probe-tool $ffprobe
python tests/profile_interop.py --reference $ffmpeg --probe-tool $ffprobe tests/fixtures/Twilight-Slices.mp4
# 生成可选的本地基准样片，需支持 libx264、lavfi 和 AAC 的编码工具；不覆盖已有文件。
New-Item -ItemType Directory -Force build/ms-bench | Out-Null
& $encoder -nostdin -n -f lavfi -i 'testsrc2=size=1920x1080:rate=24:duration=30' -f lavfi -i 'anullsrc=r=48000:cl=stereo:d=30' -pix_fmt yuv420p -c:v libx264 -profile:v high -preset veryfast -crf 23 -x264-params 'threads=4:slices=4:scenecut=0:keyint=48' -c:a aac -b:a 128k -aac_pns 0 -ar 48000 -ac 2 build/ms-bench/1080p-4slice.mp4
python tests/video_bench.py build/ms-bench/1080p-4slice.mp4 --render
# 将同一视频流重复四次并配连续静音轨，测 120 秒，不重新压缩视频。
& $encoder -nostdin -n -stream_loop 3 -i build/ms-bench/1080p-4slice.mp4 -f lavfi -i 'anullsrc=r=48000:cl=stereo:d=120' -map 0:v:0 -map 1:a:0 -t 120 -c:v copy -c:a aac -b:a 128k -aac_pns 0 -ar 48000 -ac 2 build/ms-bench/1080p-120s.mp4
python tests/video_bench.py build/ms-bench/1080p-120s.mp4 --render
```

`--render` 用真实 Windows waveOut 静音输出并在原分辨率离屏绘制。从暂停首帧恢复开始计时，不计入探测和准备首帧的时间。按约 2 ms 的间隔轮询桌面传输快照，统计不同的显示索引；这不是显示器刷新率或音画实际感知延迟。结果见[项目交接记录](PROJECT.md#验证记录)。

## Main / High 独立复测

`tests/profile_vectors.py` 使用 13 个固定 x264 向量，每个 160×96、24 帧、1 秒。依次验证显示时间、原文件位置是否发生重排、全帧 I420 参考摘要及 12 次非顺序读取，另拒绝 6 个无效头。包含 CABAC 和 CAVLC、三参考、B 金字塔、显式/隐式加权、时间直接预测、有符号 CTTS、8×8 变换和 medium 预设。默认测试不需要安装外部媒体工具。

`tests/fixtures/Twilight-High.mp4` 与 Baseline 版同源，视频编码使用 libx264 High medium、`threads=1:keyint=24:scenecut=0`，480×270、24 fps、192 帧，打开 CABAC、8×8、3 个参考、最多 3 个 B 帧、B 金字塔及加权预测，AAC 为 48 kHz 单声道。只在准备对照数据时使用独立工具。可选全矩阵复测（Windows PowerShell，变量指向本地可信命令行工具）：

```powershell
python tests/profile_interop.py --extra --generate --encoder $encoder --reference $ffmpeg --probe-tool $ffprobe
python tests/profile_interop.py --reference $ffmpeg --probe-tool $ffprobe tests/fixtures/Twilight-High.mp4
```

## Baseline 独立复测

`tests/fixtures/Twilight.mp4` 是本项目《暮色航线》的 480×270、24 fps、8 秒、单声道 48 kHz 版。测试输入由原 AVI 取出缩放后的 YUV420P 和 WAV，再以 x264 Baseline、ultrafast、`cabac=0:ref=1:bframes=0:no-deblock=1:threads=1:keyint=24:scenecut=0` 和 AAC 128k（禁用 PNS/TNS/IS）生成。只在准备样本时使用独立命令行编码工具，不在播放、构建或默认回归时调用。

`tests/fixtures/baseline.mp4` 是两秒独立测试图和正弦信号；启用去块、双声道、每 12 帧一个同步点，180 行需从宏块边界裁剪。生成参考命令如下，版本差异可能改变具体压缩数据，默认回归使用随项目保留的固定样本，而不重新编码。

```text
ffmpeg -f lavfi -i testsrc2=size=320x180:rate=25:duration=2 -f lavfi -i sine=frequency=431:duration=2:sample_rate=48000 -pix_fmt yuv420p -c:v libx264 -profile:v baseline -preset veryfast -x264-params cabac=0:ref=1:bframes=0:deblock=0,0:threads=1:keyint=12:scenecut=0:weightp=0 -c:a aac -b:a 128k -aac_pns 0 -ar 48000 -ac 2 baseline.mp4
```

编码工具为本机 FFmpeg 8.1.2，独立参考解码为 8.1.4。`tests/avc_vectors.py` 在三种构建中检查 50 帧参考 I420 摘要、7 次定位、`baseline.s16.zlib` 中对齐到 2 秒的 96000 对双声道参考采样（最多 1 个 S16 单位误差）、5 次音频定位及 6 个异常用例。默认测试不需要安装外部编码或解码工具。

可选：对真实 Rattle ELF 做逐字节独立比对，`--reference` 传入本地可信测试工具路径；目前该脚本的 PCM 对照只适用于 48 kHz、至少两块非静音音频的样本。`--pns` 在启用感知噪声替代时对照声道能量，不要求随机相位相同。

```powershell
python tests/avc_interop.py tests/fixtures/Twilight.mp4 --reference $ffmpeg
python tests/avc_interop.py tests/fixtures/baseline.mp4 --reference $ffmpeg
```
