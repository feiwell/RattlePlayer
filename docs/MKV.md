# 0.10 · 本地 Matroska、多音轨和文本字幕

## 播放与定位

`src/video.rs` 根据 EBML 文件头选择 `src/mkv.rs`。不调用系统分离器或转码器，也不把整个文件解压到内存。`src/ebml.rs` 以 64 KiB 文件窗口读取带边界的变长整数和元素，支持单帧、Xiph、固定长度及 EBML 差分音频分包。读取器的元素预算为 400 万。仅最外层 Segment 可用未知长度，且必须延伸到文件末尾。

`src/mkv.rs` 解析 Info、Tracks 及各 Cluster 的 SimpleBlock 和 BlockGroup，记录包体位置、大小和时间。每个块的相对时间码为有符号整数，可早于本簇基准。视频轨按文件顺序解码，按 PTS 排列输出；首个视频包须为最早的同步画面。定位依赖 SimpleBlock 关键帧标志或未带 ReferenceBlock 的 BlockGroup，分别由 AVC 或 HEVC 解码器恢复参考队列。HEVC 开放 GOP 的前导图像可能需要前一个同步点。打开时扫描块头建索引，不依赖 Cues；大文件的探测与打开可能较慢。

- 一条 `V_MPEG4/ISO/AVC`（8 位）或 `V_MPEGH/ISO/HEVC`（8/10 位），CodecPrivate 分别包含 avcC 或 hvcC，每块一个完整画面。支持边界见 [AVC/AAC](AVC-AAC.md) 和 [HEVC](HEVC.md)。上限 4096×2160，单帧 32 MiB，50 万幅画面。最多 50 万个 Cluster。
- 可无音轨，或在多条连续的音轨中选择一条：单/双声道 `A_AAC` / `A_AAC/MPEG4/LC`、16 位 `A_PCM/INT/LIT` 或标准 `A_AC3`。优先首条可用的默认音轨，否则选首条可用音轨。不能处理的编码 ID 不列入目录；若有启用的音轨但没有可用编码则拒绝。格式参数不支持或无效时仍可能拒绝整份文件。AAC 复用 MP4 的 AudioSpecificConfig 校验，限每包 1024 个采样帧、8192 字节。所选轨最多 50 万个音频包。每个音频块的时间戳与累计采样时间的偏差不超过一个容器 tick 加微秒换算容差。
- 首幅画面为时间零，索引单位为微秒。晚到的音轨补零，早到的音轨裁剪，跳转用同一偏移。支持 AAC 和 AC-3 的显式 CodecDelay（最多 1 秒）；无此字段且 tick 不超过 1 ms 时，音频若领先约整数个 AAC 包，在一个 tick 的容差内按整包对齐。这是针对量化后的时间戳的近似处理，不保证任意封装的无缝或采样级同步。
- 末帧时长优先用 BlockDuration。若 Segment 时长与最后一帧加默认帧时长相符则使用 Segment 终点；音轨有额外填充时，若全部画面时间与标称值相符，使用未逐帧取整的 DefaultDuration 计算总长，否则按末帧加默认时长估算。没有上述时长信息时按最后两个 PTS 间距估算。可变帧率下的末帧时长可能不精确。
- 不支持多段、流式未知长度 Cluster、多视频、视频 lacing、轨道压缩或加密、动态编码参数、DiscardPadding、音频断续、E-AC-3、DTS、Opus 或 MKV 内的 FLAC / MP3。附件、章节和字体不会被加载。请仅使用可信的本地测试文件。

## 轨道协议与切换

`--video FILE [TrackNumber]`、`--frames FILE [TrackNumber]` 和 `--probe FILE [TrackNumber]` 接受可选的 MKV 音轨号（十进制非零 u32，不是 TrackUID 或零基序号）。RPV1 用于 PCM 和无声轨，RPV2 为 AAC-LC，RPV3 为 AC-3；头中声道数是源通道数，PCM 输出始终为双声道。非 MKV 不接受轨号。

`--tracks FILE` 输出小端 `RPT1` 目录。头 `<4sIII>` 是标记、默认音轨号、条目数和字幕包数。按文件顺序每条 `<7I>` 是轨号、编码（1 PCM、2 AAC、3 AC-3、4 UTF-8、5 ASS）、默认标记、采样率、声道数、语言和名称字节数，随后是两串 UTF-8 字节。字幕包 `<IQQQI>` 是轨号、相对首幅画面的起止微秒、文件偏移和大小。最多 65 条轨道含视频，目录最多 64 项及 10 万个字幕包，单包上限 64 KiB。

`desktop/tracks.py` 在选中后按偏移读取 `S_TEXT/UTF8` 或 `S_TEXT/ASS`；只收有明确 BlockDuration 的单帧可见文本包。ASS 包按前八个逗号切分，保留对白中的逗号，使用块时间而非外挂格式中的 Start/End。无外挂时自动选择首条带默认标记的文本轨，未标默认的轨可手选。字幕切换不重开解码器。音轨切换按声卡已播放位置换算新采样率，重建两个核心进程并定位，可能有短暂停顿和相位对齐误差。断点按默认音轨时间基保存；不保存选择的轨号。

## AC-3 范围

`src/ac3.rs` 每包解一个同步帧（1536 个每声道采样，6 个音频块），核对帧头、长度、两段 CRC、指数与尾数。`src/ac3_alloc.rs` 做位分配，见[标准数表说明](AC3-TABLES.md)。`src/ac3_synth.rs` 实现长短变换、KBD 窗和重叠相加。支持 32、44.1、48 kHz、bsid ≤ 8、最多六个输入通道。后置和中置按码流系数归一化混入 Lo/Ro 立体声，LFE 不加入输出。忽略对白归一化和动态范围压缩，不做环绕直通。每帧用 CRC 初始化抖动序列，定位时预解码前最多两帧复原重叠。抖动与参考实现不同，不承诺 PCM 位一致。

## 外挂字幕

`desktop/subtitles.py` 在后台读取同名 SRT，缺失或不可用时尝试同名 ASS。`desktop/app.py` 以这次加载的请求编号过滤迟到结果，读取手动替换失败时保留已载入的字幕。按实际播放采样位置换算毫秒，二分查找开始时刻包含、结束时刻不包含的字幕区间，支持重叠和回跳。手动关联仅在本次程序运行期间保留，清空队列会解除关联。`desktop/view.py` 在普通窗口和全屏将描边文字绘制在缩放后的画面上，不修改解码帧；迷你窗口隐藏字幕。

单文件最多 4 MiB、5 万条、单行 16384 字符；同一时刻最多 16 条、合计 4096 字符。显示时按宽度换行，最多 4 行，超过画幅时省略。推荐 UTF-8；识别 UTF-16 BOM，UTF-8 解码失败时回退 GB18030。ASS 只显示 Events 中的 Dialogue 文本，支持换行和硬空格，去掉样式、绘图等控制段，不渲染卡拉 OK、特效或嵌入字体。操作见 [运行说明](../README.md#音轨与字幕)。

## 复测

`tests/fixtures/Twilight.mkv` 是原创四切片 MP4 的直接转封装。打包时改名为 `Twilight-MKV.mkv` 以便自动匹配中文字幕而不影响同目录 MP4 和 AVI。样片首个视频时间戳 21 ms，首个音频时间戳 0 ms；归零后视频时长 8 秒，AAC 裁去 1024 个起始采样帧。默认测试不需要第三方媒体工具。

```powershell
python tests/check.py
wsl -d Ubuntu -e bash scripts/wsl.sh host-test
wsl -d Ubuntu -e bash scripts/wsl.sh test
python -B -W error::ResourceWarning -m unittest discover -s tests -p '*_test.py'
python scripts/portable.py
```

0.7 的 `tests/fixtures/Twilight-Tracks.mkv` 保留视频和原 AAC 包，增加低电平立体声 AC-3 提示音、44.1 kHz 单声道 PCM 提示音、中文 UTF-8 和英文 ASS 轨。默认测试无需外部工具。独立对照可用带 AC-3 编解码器的本地 FFmpeg 执行下列命令；测试脚本只处理本地合成信号。`--dither-check` 将同一段压缩数据连续输入参考解码器，排除每轮前 256 个重叠样本，检查不同抖动相位对比较结果的影响。具体结果见[交接记录](PROJECT.md#验证记录)。

```powershell
python -B tests/ac3_interop.py --dither-check --reference $ffmpeg
```

可选的本机全高清测试使用 [先前的合成片](AVC-AAC.md#05-多切片与连续播放复测)，`$ffmpeg` 指向带 Matroska 封装器的测试工具。这里只重封装本地合成文件，播放不依赖该工具。

```powershell
New-Item -ItemType Directory -Force build/mkv-interop | Out-Null
& $ffmpeg -nostdin -n -i build/ms-bench/1080p-4slice.mp4 -map 0:v -map 0:a -c copy build/mkv-interop/1080p.mkv
python -B tests/video_bench.py build/mkv-interop/1080p.mkv --render
```
