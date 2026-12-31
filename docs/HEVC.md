# 0.12 · H.265 / HEVC 解码与 SDR 预览

建议先用包内 `Twilight-10-Tracks.mkv` 或 `Twilight-10.mp4` 测试。两者使用同一段 8 秒、480×270、24 fps 的原创画面，含 8 个 I、40 个 P 和 144 个 B 帧。前者带三条测试音轨和中英文字幕，后者仅有 AAC-LC。样片从项目原有 8 位素材重新编码，**不是原生 HDR 摄影素材**；低位精度另有逐码值合成渐变验证。保留 0.9 的 8 位 B 帧样片和 0.8 的单参考样片供对照。播放不调用外部解码器，x265、FFmpeg 和 FFprobe 只用于生成本地测试数据和独立比对。

## 哪些文件能播

- 非分片 MP4/MOV 的 `hvc1`、`hev1`，或本地单 Segment MKV 的 `V_MPEGH/ISO/HEVC`。需要完整 hvcC（上限 64 KiB）、单套 VPS/SPS/PPS；允许样本中重复完全相同的参数集。一个视频包对应一幅完整图像，每包最多 4096 个 NAL，长度字段支持 1、2、4 字节。没有 Annex B 裸流入口。
- 8 或 10 位逐行 4:2:0、单层、每帧一个或多个按完整 CTU 行分隔的独立切片。支持 Main、Main 10 和受限的纯帧内配置。可读 I/P/B、短期多参考、双向加权像素预测、B 金字塔、多个时间子层，以及部分带 CRA 和前导画面的开放 GOP。首个容器样本仍须为最早显示的同步画面，参数集须固定。
- 包含 CABAC、16/32/64 CTU、35 种帧内模式、对称和非对称分区、Skip/Merge/AMVP、时间运动候选、分数像素插值、量化组、4–32 点整数变换、去块和 SAO。单独一个 WPP 切片、编码宽高至少 1280×720、CTU 为 32 或 64 时，四路并行重建 CTU 行。其余受支持的画面保持串行重建。HRD 元数据在边界检查后跳过，时钟仍以容器为准。
- **暂不支持** 长期参考、tiles、依赖切片、PCM 编码块、自定义缩放列表、9/12 位、色度与亮度位深不一致、HDR 显示、4:2:2 或 4:4:4。支持 hvcC 不等于后续每个切片都能解码。请只使用可信样片。

## 实现

`src/video.rs` 在 RPV1/2/3 头中使用编码 5 表示 AVC，6 表示 HEVC 8 位，7 表示 HEVC 10 位。先核对 hvcC、参数集、亮度与色度位深，按实际样本格式而非仅按 profile 名称选择协议。`--frames` 每次接收小端 u32 显示帧号，返回 `<II>` 帧号和字节数，接着是无行填充的 Y、Cb、Cr 平面。8 位 I420 每帧 `宽×高×3/2` 字节；10 位 `yuv420p10le` 每帧 `宽×高×3` 字节，每样本低 10 位有效的小端 u16，不是 P010。回跳从容器同步样本重建参考。

### 10 位解码与 SDR 预览

HEVC 8/10 位解码共用 u16 工作平面和未裁剪参考帧。10 位 QP 偏移为 12，片 QP 允许 −12..51，内部 QP′ 为 0..63，量化组差值范围 −32..31。CABAC 初始化仍用偏移前的实际片 QP 限幅到 0..51。预测、反量化、反变换、去块和 SAO 均按位深处理，去块阈值在查表后按 4 倍缩放。色度去块索引沿用原项目与参考解码一致的输入上限 57。原始画面传输不先丢弃低两位。

### 色彩转换与限制

`src/hevc_params.rs` 保留 SPS VUI 中的全范围标志、原色、传递特性和矩阵编号。画面信息逐字段优先采用码流标记，再用 MP4 `colr` 或 MKV `Colour` 的受支持字段补全。桌面打开帧通道后，通过小端 u32 `0xfffffffc` 查询 36 字节的色彩、显示比例和裁切信息。`0xfffffffb` 返回相同结构，表示可使用帧号第 30 位请求提前解码。`0xfffffffa` 还支持第 29 位的 Main 10 SDR 行式 RGB8 请求。原始帧达到 2 MiB 时，桌面端会按编码类型优先尝试相应查询。遇到管道关闭时，会重新连接并使用 `0xfffffffc`。早于几何查询协议的核心仍须更新。两个标志均保持图像字节数不变，响应回显完整命令。原来的 `0xfffffffe` 仍只查四个色彩字节。查询不推进帧号，`0xffffffff` 退出。

- 第 29 位只接受 Main 10 的普通 SDR 预览。每行依次传送整行 R、G、B 三个字节平面。`src/sdr_preview.rs` 保留 10 位精度直到矩阵和舍入完成，Windows 端按步长映射并合并三个通道。原始 YUV 和参考图像不变。BT.2020 原色、PQ 及 HLG 仍交给桌面端。
- `desktop/video.py` 对没有色彩标记的 8 位 AVC 和 HEVC 保留原 Pillow 路径。收到的带色彩标记 YUV 和原始 Main 10 使用 `desktop/color.py`，检查原始长度、偶数尺寸及 10 位样本上限，保留低两位。有限范围亮度按 16..235、色度按 16..240 归一化，10 位乘 4。全范围按 255 或 1023 归一化，色度中点为 128 或 512。每个色度样本覆盖对应的 2×2 亮度块，未校正不同的色度采样位置。
- 矩阵编号 1 采用 BT.709，5 和 6 采用 BT.601，9 采用 BT.2020 非恒定亮度。未指定及其他矩阵回退 BT.601，不能准确表示恒定亮度等其他编码。SDR 原色编号为 9 时采用理想零黑 gamma 2.4 转到线性空间，将 BT.2020 原色转到 BT.709 并裁剪，再以相同 gamma 编码。其他 SDR 传递曲线不单独校正。
- 传递特性 16 和 18 分别启用 PQ、HLG。先从 YCbCr 转成非线性 RGB，再查表得到 PQ 绝对亮度或 HLG 场景光。HLG 假定峰值 1000 cd/m²、零黑和系统 gamma 1.2。HDR 原色编号为 9，或原色未指定且矩阵为 9 时，按 BT.2020 计算并转到 BT.709，其余按 BT.709 近似。用线性亮度 L（cd/m²）对三个通道施加相同增益，亮度曲线选用 `L / (L + 80)`。最后裁剪并输出 sRGB 8 位。此曲线是播放器的固定预览选择，强饱和色可能裁剪。
- 未用母版亮度、内容峰值、动态元数据或显示器 ICC 校准。未实现原生 HDR 及 10 位显示输出。
- 原始预取上限为 4 帧、24 MiB。另有一个 8 MiB 内的 RGB 预转换槽。超出该槽的大图在单独的显示线程转换，最多等待一张成品，暂停和跳转时排空旧请求。转换达到 524288 像素时，按色度行划分给最多四个共享工作线程。临时转换内存另计。

### 码流解码

`src/hevc_params.rs` 解析 hvcC 和切片头，按流中的原始字节距离核对行入口，将防竞争字节换算成去转义后的边界。`src/hevc.rs` 递归遍历编码树和变换树，处理部分 CTU、量化组、亮度和色度重建顺序。每行 WPP 子流使用独立的读取上界，从上一行第二个 CTU 继承概率状态，并检查算术终止位与对齐填充。整帧重建和滤波通过后才更新参考和运动场，输出副本按 SPS 窗口裁剪。

`src/hevc_cabac.rs` 和 `src/hevc_coeff.rs` 处理上下文、残差扫描、符号隐藏与 Rice 编码；`src/hevc_intra.rs`、`src/hevc_inter.rs` 实现预测，`src/hevc_transform.rs` 反量化和反变换，`src/hevc_filter.rs` 先去块再按原始去块邻居执行 SAO。标准见 [ITU-T H.265](https://www.itu.int/rec/T-REC-H.265/en)，初始化数值和许可见 [HEVC 数表说明](HEVC-TABLES.md)。

### B 帧、参考管理和随机访问

`src/hevc_dpb.rs` 从符合条件的上一幅时间层零图像还原完整 POC，按显式或预测的短期 RPS 选择保留图像。L0 按过去、未来排列，L1 反过来；按片头构造各自的活动列表并应用列表修改。运动场保存局部索引和该图像的原始参考 POC，避免参考队列压缩后旧索引指向其他图像。只在整帧重建和滤波成功后提交新队列。SPS 容量上限 16，当前使用的短期参考最多 8 幅，列表各最多 15 项（可重复）。按每个亮度像素 4 字节估计，保留参考加当前图像的预算为 256 MiB；不包含显示缓存和临时工作区，不是整个进程内存上限。大分辨率叠加多参考可能超过预算。

`src/hevc_mv.rs` 处理 AMVP、空间和时间 Merge、双向组合、POC 距离缩放及零向量补齐；`src/hevc_mc.rs` 使用带符号中间值（8 位 Q6、10 位 Q4）做单向、双向和显式加权预测，最终合成才舍入限幅。去块按实际参考 POC 和运动矢量判别边界，允许两个列表的配对交换。

MP4 的 CTTS 和 MKV 的块时间戳决定显示顺序，压缩包、同步点和解码器仍按解码序工作。`src/frame_cache.rs` 将重排缓存限制为最多 18 幅、64 MiB。缓存满时优先保留尚未显示且离播放位置最近的画面。开启预读时，发送中的回复和紧接着的一次回复可各占一个额外表面。3840×2160 Main 10 的一张图为 24,883,200 字节，重排缓存最多存两张。两个回复缓冲、参考队列和解码工作区均在该缓存预算之外。连续播放经过 CRA 时保留其前导画面所需的旧参考；直接从 CRA 开始时跳过早于起点显示的 RASL。如果定位目标本身是这样的前导图像，就从前一个同步点重建。长 GOP、超出显示缓存的回跳可能较慢。

## 复测

默认 `test` 无需第三方视频工具。`tests/hevc_vectors.py` 保留 0.8 的 540 帧、120 次视频定位、8 次 AAC 定位和 24 个异常输入。`tests/hevc_b_vectors.py` 检查另外 14 份小码流和两种完整封装：720 帧参考摘要和时间顺序、128 次定位、20 个冷启动序列请求、8 次 AAC 定位及 16 个异常用例。`tests/mkv_desktop_test.py` 在第 99 帧（从 0 起，4.125 秒）暂停切换 AC-3 和英文字幕，再与 MP4 相同显示位置的 RGB 比较。

`tests/hevc10_vectors.py` 增加 17 份小样本和两份完整封装，共 792 帧原始 10 位平面摘要、152 次视频定位、8 次 AAC 定位和 19 个异常用例。渐变样本第一行前 32 个亮度值为连续的 64..95，三平面均覆盖低位 0、1、2、3。另有负 QP、滤波、加权预测、WPP、非整 CTU 裁剪和开放 GOP。桌面测试在 8 位和 10 位两种样片上执行相同的暂停与换轨流程。

0.11 新增 `tests/color_vectors.py`，检查 5 份样片的原始平面、查询和定位、可选字段缺省、SPS 与容器冲突及异常回复。桌面用 `tests/color_math_test.py` 做浮点参考和条带覆盖检查，`tests/video_color_test.py` 检查协议、播放切换、定位和灰阶、彩条。随包 `Color-PQ.mp4` 与 `Color-HLG.mkv` 各 72 帧，使用相同码值和不同传递特性，供对比显示。

可选的色彩复测需要本地带 libx265 的编码工具和带 zscale 的参考工具。生成目录应为空。独立对照选择中心对齐、最近邻色度以匹配桌面路径，逐像素核对固定样片首帧。HDR 由 zscale 解至线性光，再独立以双精度应用播放器的固定映射。HLG 的系统增益处理不同，只对照中性区域，彩条另由桌面测试覆盖。

```powershell
python -B tests/color_generate.py --encoder $encoder --out build/color-bars
python -B tests/color_interop.py --reference $ffmpeg
python -B -m unittest discover -s tests -p '*color*test.py'
```

可选对照（Windows PowerShell，`$encoder` 为带 libx265 的本地测试工具，`$ffmpeg`、`$ffprobe` 为独立参考工具；10 位流式对照使用 NumPy）：

```powershell
wsl -d Ubuntu -e bash scripts/wsl.sh test
python -B tests/hevc_interop.py --encoder $encoder --reference $ffmpeg --probe-tool $ffprobe --generate-only --extended
python -B tests/hevc_interop.py --reference $ffmpeg --probe-tool $ffprobe --extra --extended
python -B tests/hevc_b_interop.py --encoder $encoder --reference $ffmpeg --probe-tool $ffprobe --extra --generate-only
python -B tests/hevc_b_interop.py --reference $ffmpeg --probe-tool $ffprobe --extra
python -B tests/hevc10_interop.py --encoder $encoder --reference $ffmpeg --probe-tool $ffprobe --extra --generate-only
python -B tests/hevc10_interop.py --reference $ffmpeg --probe-tool $ffprobe --extra
```

本机编码工具在 `build/hevc-tools` 中隔离，不是发行依赖。另可生成 15 秒压力样片并测桌面传输（不覆盖已存在文件）：

```powershell
New-Item -ItemType Directory -Force build/h9-more | Out-Null
& $encoder -nostdin -n -f lavfi -i 'testsrc2=size=1920x1080:rate=24:duration=15' -f lavfi -i 'anullsrc=r=48000:cl=stereo:d=15' -c:v libx265 -preset fast -tag:v hvc1 -pix_fmt yuv420p -x265-params 'pools=4:frame-threads=2:log-level=error:keyint=48:open-gop=1:scenecut=0' -c:a aac -ar 48000 -ac 2 build/h9-more/1080p.mp4
& $ffmpeg -nostdin -n -i build/h9-more/1080p.mp4 -c copy build/h9-more/1080p.mkv
python -B tests/video_bench.py build/h9-more/1080p.mkv --render
New-Item -ItemType Directory -Force build/ten-more | Out-Null
& $encoder -nostdin -n -f lavfi -i 'testsrc2=size=1920x1080:rate=24:duration=15,format=yuv420p10le' -f lavfi -i 'anullsrc=r=48000:cl=stereo:d=15' -c:v libx265 -preset fast -tag:v hvc1 -pix_fmt yuv420p10le -profile:v main10 -x265-params 'pools=4:frame-threads=2:log-level=error:keyint=48:open-gop=1:scenecut=0' -c:a aac -ar 48000 -ac 2 build/ten-more/1080p.mp4
& $ffmpeg -nostdin -n -i build/ten-more/1080p.mp4 -c copy build/ten-more/1080p.mkv
python -B tests/hevc10_stream.py --reference $ffmpeg build/ten-more/1080p.mp4 build/ten-more/1080p.mkv
python -B tests/video_bench.py build/ten-more/1080p.mkv --render
```

`--render` 使用真实 waveOut 静音和全分辨率离屏绘制，统计不同帧号，不能代替可见窗口刷新率或感知同步测试。实测见[交接记录](PROJECT.md#验证记录)。

用上一段的 1080p 合成片测试转换开销时，可以只改 SPS 色彩标记。该操作不把 SDR 画面转换为真正的 HDR 素材，仅适合计时。

```powershell
New-Item -ItemType Directory -Force build/color-bench | Out-Null
& $encoder -nostdin -n -i build/ten-more/1080p.mp4 -c copy -bsf:v 'hevc_metadata=colour_primaries=9:transfer_characteristics=16:matrix_coefficients=9:video_full_range_flag=0' build/color-bench/1080p-pq.mp4
& $encoder -nostdin -n -i build/ten-more/1080p.mp4 -c copy -bsf:v 'hevc_metadata=colour_primaries=9:transfer_characteristics=18:matrix_coefficients=9:video_full_range_flag=0' build/color-bench/1080p-hlg.mkv
python -B tests/video_bench.py build/color-bench/1080p-pq.mp4 --render
python -B tests/video_bench.py build/color-bench/1080p-hlg.mkv --render
```
