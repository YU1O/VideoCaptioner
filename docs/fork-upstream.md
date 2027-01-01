# 本地 Fork 维护与上游回迁说明

这个仓库是 `WEIFENG2333/VideoCaptioner` 的个人定制版本，基于上游 `v1.3.3` 改造，长期分支为 `local-bridge`。

本地版本主要增加了 Qwen3-ASR / MOSS-Transcribe-Diarize 的本地桥接和音频预处理支持，同时保留了一些从上游主分支回迁的修复和功能。后续跟上游更新时按“按需挑选、逐个验证”的方式处理，不直接 merge/rebase 整个上游分支。

## 仓库与目录约定

- 开发仓库：`C:\Projects\VideoCaptioner`
- 安装运行目录：`C:\Tools\VideoCaptioner`
- 远程仓库：
  - `origin`：`https://github.com/YU1O/VideoCaptioner.git`
  - `upstream`：`https://github.com/WEIFENG2333/VideoCaptioner.git`（推送地址已设为 `no_push`）
- 主分支：`local-bridge`
- 本地基线标签：`local-2026-12-28`（`dc7b46c`）
- 上游参考版本：`v1.4.1`、`v1.4.2`；上游 `v2.0.0`（2026-12-30）已选择性审查，因架构重写不整体跟踪
- 注意：本地 fork 历史和上游仓库没有共同 merge-base（上游历史经过重写），不要用 `v1.3.3..v1.4.2` 统计上游提交；按相邻上游发布 tag 对比，或用 `git diff v1.3.3 v1.4.2` 看文件差异。

## 上游同步游标

以后继续跟踪上游时，从下面记录的起点开始，只筛新增提交，不需要从头再筛。

| 项目 | 值 |
| --- | --- |
| 上游基线 | `df59289`（对应上游 `v1.3.3`，2025-03-03；本地 `v1.3.3` 树哈希与之一致） |
| 已筛选到 | 上游 `v2.0.0`（2026-12-30）；含 `v1.4.2..v2.0.0` 全部 104 个提交，其中上次已覆盖到 `95842ec` |
| 上次筛选日期 | 2026-12-30 |
| 本地对应提交 | `local-bridge` 最新提交（最近一批：本地 CLI 薄适配层与 Faster Whisper auto 设备对齐） |
| 下次筛选命令 | `git -C C:\Projects\VideoCaptioner -c http.proxy=http://127.0.0.1:7897 fetch upstream --tags`，然后 `git -C C:\Projects\VideoCaptioner log --no-merges --reverse --oneline v2.0.0..upstream/master` |

每次筛选完成后，把“已筛选到”更新为新的 `upstream/master` 提交（并记录日期、本地对应提交和本次结论）；如果上游历史再次被重写，则先按新的上游 tag/树核对基线。

仓库内容与安装目录的对应关系：

| 仓库内容 | 安装目录 | 说明 |
| --- | --- | --- |
| `app\` | `C:\Tools\VideoCaptioner\app\` | 应用源码 |
| `prep\` | `C:\Tools\VideoCaptioner\prep\` | 音频预处理脚本与过滤器；`prep\models\` 是运行时模型目录，同步时保护不覆盖、不清理 |
| `main.py` | `C:\Tools\VideoCaptioner\_pystand_static.int` | 程序入口 |
| `cli.py` | `C:\Tools\VideoCaptioner\cli.py` | 命令行薄适配层入口 |
| `scripts\` | 不同步 | 开发/同步工具 |
| `docs\` | 不同步 | 文档 |
| `resource\` | 不同步 | 安装目录 `resource\translations` 为 `zh_HK`（`.qm/.ts`），仓库为 `zh_TW`；`resource\bin` 为运行时二进制，暂不自动覆盖 |

`AppData\settings.json`、模型目录和 `runtime\` 均不在同步范围内，同步脚本不会改写用户配置。

## 本地改动分类

本地分支相对 `v1.3.3` 的改动大致分为三类。

### 1. 上游修复与功能回迁

这些提交主要是把上游/主分支已有的修复或功能回迁到 v1.3.3 代码结构上：

- `ff57f0c` 更新剪映接口版本并检查返回码
- `6576c0b` faster-whisper 过滤幻觉文本、限制 float16 到 RTX 50 系
- `a056a07` 去除 Whisper API Key 首尾空白
- `81d2305` 修正双语 ASS 原文与译文的上下顺序
- `8564b2a` 下载模型后按已下载列表重建下拉框
- `ab4e32d` 支持删除字幕行、批量处理拖入文件夹
- `83e6b7e` 增加视频合成质量选择（CRF 与编码预设）
- `025bd0b` 回迁主分支第三批（语言自动检测、选中行重译、多音轨、下载与 LLM 日志）
- `d348e0b` 选择性回迁 2.0 优先项（Bing 翻译、LLM 优化校验、双语布局/圆角长视频、同语种双轨识别）

后续再回迁上游改动前，先确认上游对应版本是否已包含这些改动，避免重复挑选或覆盖本地已有实现。

### 2. 本地 ASR 桥接（核心定制）

相关提交：

- `a01a174` 本地 Qwen3-ASR/MOSS 集成、音频预处理和长视频优化
- `ee9d3d5` 显示 MOSS/Qwen 进度、隐藏 worker 控制台窗口
- `380711f` 统一本地 ASR 目录路径
- `dc7b46c` 支持 Qwen3-Audio shared venv 布局
- `5ddfe8c` 集中管理本地 ASR 路径解析

关键文件和目录：

- 新增：
  - `app\common\local_paths.py`
  - `app\core\bk_asr\local_bridge.py`
  - `app\core\bk_asr\moss_asr.py`
  - `app\core\bk_asr\qwen3_asr.py`
  - `app\components\LocalASRInfoWidget.py`
  - `prep\audio_prep.py`
  - `prep\filters\*`
- 修改（与上游可能冲突的重点文件）：
  - `app\common\config.py`
  - `app\core\entities.py`
  - `app\core\task_factory.py`
  - `app\core\bk_asr\transcribe.py`
  - `app\core\bk_asr\faster_whisper.py`
  - `app\components\transcription_setting_card.py`
  - `app\thread\batch_process_thread.py`

回迁涉及这些文件的上游改动时，应手动合入需要的 hunks，保留本地桥接代码、配置项和进度显示逻辑。

### 3. 本地开发工具

- `scripts\sync-to-installed.ps1`：把仓库代码同步到安装目录
- `docs\fork-upstream.md`：本说明
- `app\cli\`、`cli.py`、`docs\cli.md`：本地旧架构上的命令行薄适配层
- `app\cli` 复用 `TaskFactory` 与现有任务线程；Faster Whisper 的 `auto` 设备选项与 Qwen3/MOSS 对齐，优先 CUDA、不可用时回退 CPU
- `app\core\ocr\`、`app\core\hardsub\`、`app\view\hardsub_interface.py`、`app\thread\hardsub_thread.py`：硬字幕 OCR 提取（选择性移植上游 `f620e45` 的抽帧/区域检测/变化检测/去重管线），OCR 引擎改写为桥接本地 `C:\AI\Paddle-OCR\bridge.py` 的 PP-OCRv6；安装版运行时需额外安装 `numpy`

## 路径配置

路径解析集中在 `app\common\local_paths.py`，支持环境变量覆盖：

| 环境变量 | 作用 | 默认值 |
| --- | --- | --- |
| `VIDEO_CAPTIONER_LOCAL_AI_ROOT` | 本地 AI 项目根目录 | `C:\AI` |
| `QWEN3_ASR_HOME` | Qwen3-Audio/ASR 项目目录 | `<AI_ROOT>\Qwen3-Audio\ASR` |
| `MOSS_ASR_HOME` | MOSS-Transcribe-Diarize 项目目录 | `<AI_ROOT>\MOSS-Transcribe-Diarize` |
| `PADDLE_OCR_HOME` | Paddle-OCR 项目目录（含 `bridge.py` 与 `.venv`） | `<AI_ROOT>\Paddle-OCR` |
| `VIDEO_CAPTIONER_PREP_HOME` | 音频预处理目录 | `<安装目录>\prep` |
| `VIDEO_CAPTIONER_PREP_PYTHON` | 预处理 Python 解释器（可选） | 自动从 Qwen3/MOSS 项目 `.venv` 查找 |

未设置环境变量时，Qwen3/MOSS 的项目目录还可以根据当前模型目录向上查找桥接脚本自动推断；移动 VideoCaptioner 安装目录不需要修改 `prep` 路径。

`AppData\settings.json` 中已保存的模型绝对路径不会被自动改写；如果要移动模型目录，在设置页重新选择模型目录，或设置对应环境变量即可。

## 同步到安装目录

运行同步前先关闭 `VideoCaptioner.exe`。脚本会检测目标进程并拒绝覆盖正在运行的程序。

```powershell
# 只预览会改哪些文件
& C:\Projects\VideoCaptioner\scripts\sync-to-installed.ps1 -DryRun

# 执行同步
& C:\Projects\VideoCaptioner\scripts\sync-to-installed.ps1

# 同步并清理目标目录中已不存在的旧 .py 文件
& C:\Projects\VideoCaptioner\scripts\sync-to-installed.ps1 -Clean
```

脚本特性：

- 同步 `app\`、`prep\`（保护 `prep\models\`）、`main.py` → `_pystand_static.int`、`cli.py` → `cli.py`
- 忽略 `__pycache__` / `.pyc`，复制 `.py` 后清理对应旧缓存
- 文本文件仅换行符（LF/CRLF）不同时视为未变化，不重复覆盖
- 不会改动 `runtime\`、`resource\`、`AppData\` 和模型

## 近期筛选记录

### 2026-12-29 全量筛选（v1.3.3 基线 → upstream/master）

- 本地 `v1.3.3`（`b33b389`）的树与上游 `df59289`（2025-03-03）树哈希完全一致（`1f25a4a...`），因此本次按 `df59289..upstream/master`（`95842ec`，2026-05-24）全量筛选，共 113 个提交、109 个非 merge 提交。
- 结论：把适用于当前 `app\` 旧结构的 bugfix 和小改进手动移植；大型架构重构、新渲染/CLI/打包体系不整体搬运。
- merge 提交核对：范围内真正的 merge commit 共 4 个：`3b13b36`、`ad7a36c`、`06509a5`、`95842ec`。它们各自合并的分支提交都已包含在上面的 109 个非 merge 提交中；其中 `3b13b36`、`06509a5`、`95842ec` 的合并树与分支 tip 完全一致，没有额外冲突修改；`ad7a36c` 的冲突解决结果包含剪映接口改动，本地 `app/core/bk_asr/jianying.py`（`ff57f0c`）已覆盖对应逻辑，无需重复移植。另外 `adc10ef` 虽然标题是 “Merge pull request #723”，但实际是单父提交（squash 合并），已包含在 109 个非 merge 提交里。

#### 本轮已移植

| 上游提交 | 内容 | 本地落地与取舍 |
| --- | --- | --- |
| `596234e`（core 子集） | 字幕解析/翻译失败处理 | `asr_data.py`：JSON `indent=2`、ASS 对话内 `\n`→`\N`（保留本地 `81d2305` 的上下顺序）、SRT 多行保留 `\n`、VTT 支持 `[HH:]MM:SS.mmm`/cue id/跳过 WEBVTT-NOTE-STYLE/清理内联标签、`from_ass` 以 `Default` 为原文/`Secondary` 为译文并通过样式存在性判断是否有翻译。`translate.py`：`_translate_chunk` 异常不再静默回退单条，`_parallel_translate` 修正失败块变量，失败段 ≥50% 抛错、少量失败警告。样式系统/CLI/校验器/日志语言迁移未搬。 |
| `6eefa6d` | 子进程输出流重构 | 新增 `app/core/utils/subprocess_helper.py`；`faster_whisper.py`、`whisper_cpp.py` 改用 `StreamReader` 异步读取 stdout/stderr；faster-whisper 支持 bytes 输入、临时目录处理；whisper-cpp 自动探测 `whisper-cli`/`whisper-cpp`，修复 EOF 忙等并补充异常时终止进程。模型下拉重建部分本地 `8564b2a` 已有。 |
| `a49d200` | API Key / Base URL 规范化 | `translate.py`、`optimize.py`、`split.py`、`summarization.py` 的 `_init_client` 对 `OPENAI_BASE_URL`、`OPENAI_API_KEY` 做 `strip()`，并用本地 `normalize_base_url()` 补 `/v1`、去尾斜杠；`whisper_api.py` 本地已有。 |
| `eae456a` | 转录进度条回退 | `faster_whisper.py` 增加 `last_progress` 单调保护并修复大小写 `Error` 判断；`local_bridge.py` 本地本来就是单调进度；本地没有 `ChunkedASR` 架构。 |
| `23dea33` | 设置/转录页小修 | 去掉 Faster Whisper 设置标题多余括号；“Faster Whisper 设置”；`transcription_interface.py` 的 `update_info()` 恢复 `reset_ui()`；`faster_whisper.py` 错误行同时匹配 `error`/`Error`；枚举顺序/标签微调未搬。 |
| `6119aef` | WhisperCpp 自动探测与媒体信息 | `whisper_cpp.py` 自动探测 `whisper-cli`/`whisper-cpp`；`video_utils.get_video_info()` 支持纯音频文件（视频字段为 0、不提取缩略图），并拒绝既无视频流也无音频流的文件；`video_info_thread.py` 更新错误提示。 |
| `9301050`（小修） | ASS 分辨率/翻译判定 | `to_ass()` 增加 `video_width`/`video_height` 参数（默认 1280x720）；`from_ass()` 以 `Default`/`Secondary` 同时存在判断译文；其余 import/类型清理未搬。 |
| `ec39bc5`、`4d1db6f` | 下载文件名过长 | `video_download_thread.py` 的 `outtmpl.default` 改为 `%(title).200s.%(ext)s`（采用 `4d1db6f` 的最终值）。 |
| `d967774` | LLM 日志空 usage | 上一轮已移植到 `llm_logs_interface.py`（提交 `024be00`），本轮复核无需重复。 |
| `ffc8d0c`（无依赖方案） | 双语 SRT 识别 | `asr_data.py` 新增轻量语言判断（Unicode 文字体系 + 拉丁语言停用词），不引入 `langdetect`；仅统计 2 行字幕块，不同语言比例 ≥70% 时按双语拆分，允许少量单行/多行块混入，单语多行字幕保留原文换行；新增 `tests/test_asr_data.py` 回归测试。 |
| `eb0a2a0`、`4c9e6eb`（适配） | 转录多输出格式 | 新增 `TranscribeOutputFormatEnum` 及 `transcribe_output_format` 配置，支持 SRT / ASS / VTT / TXT / All；转录页新增“输出设置”对话框 `TranscriptionSettingDialog`，`transcript_thread.py` 按格式保存，接续字幕流程时仍强制保留 SRT。另补齐 `asr_data.to_vtt()` 与 `save(.vtt)`，修复字幕页保存 VTT 报错。 |

#### 本地已有对应实现或已由早期回迁覆盖

- `9a2136b`（剪映接口版本，本地 `ff57f0c`）、`6eefa6d` UI 部分（本地 `8564b2a`）、`d0d8c66`（多音轨/音频处理，本地 `025bd0b` 等）、`1f54b70`（缓存能力，本地已有 `CacheManager` 等价实现，不引入新 diskcache 架构）
- `779e3ca`（Whisper API 连接测试）、`c9c3aa2`/`d12e18c`（视频质量 CRF/预设，本地 `83e6b7e`）、`2995dcb`（音频流信息，本地已有）、`617ef6d`（aria2c 配置，本地已有）、`86c3834`（RTX 50 `float16` 本地 `6576c0b` 已有，其余软字幕错误处理、进度条状态与 PATH 顺序已在第三次复核补齐）
- `eed4773`（FasterWhisper 幻觉过滤，本地 `6576c0b`）、`7356a39`（ASS 上下顺序，本地 `81d2305`）、`220de04`（ModelScope 进度回调，本地已有）、`82d16c4`（多线程下载，本地已有 aria2 实现）、`b6e6a5a`（语言自动检测能力，本地 `025bd0b`）、`05bf420`（删除行/文件夹拖入本地 `ab4e32d` 已有；`reveal_in_explorer`、保存后定位文件和统一 `open_folder` 已在第三次复核补齐）、`b38da06`/`76dd080`（选中行重译与进度，本地 `025bd0b`）、`adc10ef`（跨平台兼容性提交，`platform_utils` 已补充 `open_file`/`get_subprocess_kwargs`，窗口与设置页的 `open_folder` 调用已统一）
- `a4a3485`（配置默认 batch_size/thread_num 本地已是 10/10）、`06f3de4`（`handle_long_path` 幂等，本地已具备）、`a3d3dbd`（本地 ASS 过滤路径已单引号且没有对应预览渲染器）、`e5cd6ef`（platform_utils 本地已是 logger；agent 日志文案随本轮 agent loop 移植）
- `62e9840`（WhisperAPI 类型保护、字幕临时文件唯一化）、`b528cac`（平台模型过滤）、`9900001`（多语言分词与预处理）已在下方“全量复核漏搬配套”中按最终版本补齐。

#### 暂不移植（跳过原因）

- 架构重构 / 新子系统（旧 `app\` 结构不兼容，收益大且风险高）：`857d9d2`（其中 optimize、split、translate 三处 LLM 校验反馈循环及新版 split/optimize 提示词已在下方“全量复核漏搬配套”补齐）、`2293c17`、`c19e6f0`、`2a945fb`、`9e6843f`（模型列表过滤/排序、优化温度 0.2、去掉断句后短句合并调用已单独拆出移植；本地“语义/句子断句方式”选项按本地功能保留）、`339646d`、`0a0708a`（仅字幕线程中移除旧断句文件清理分支已回迁）、`a52f2ed`、`ae338c6`、`b36b056`、`0da91eb`、`059d696`（版本检查逻辑已适配双字段移植，见下文）、`ec63863`、`ce65e3b`、`292a9c1`、`905a9cf`、`e8611b1`、`2eecfa4`（模型权重与 LLM agent loop 调参已单独移植，样式 UI 仍跳过）、`17118d9`、`13d2327`、`4147ff8`、`618433d`、`00a6dfe`、`fdab06b`（视频文件名上下文已移植，圆角渲染仍跳过）、`b1a276e`、`721a3c2`（限流与缓存过期思路已按本地存储结构适配，见下文补充记录）
- 依赖/发布/CI/文档/测试/清理：`f7cc478`、`2225e99`、`8fe4c65`、`d455e86`、`2b9244d`、`e6ec39b`、`65782c6`、`c626075`、`e3922f9`、`273b57b`、`cc72fe0`、`c507870`、`85bc07e`、`7d8329d`、`aec3e39`、`8dc18f1`、`ab0e8f5`、`3e688f3`、`153cd14`、`afd7cc4`、`160ded0`、`b815b32`、`5607b30`、`e47a860`、`472baad`、`bc60f29`、`f332d9e`、`d753521`、`4ad3604`、`d88cac0`、`a8c126b`、`30332de`、`62805a2`、`575d602`（`8b1a347` 下拉框搜索已移植；`825e758` 的 FasterWhisper `--initial_prompt` 与 `b38a361` 的语言说明已在下方补齐）
- 已复核回迁：`3227f29`、`e5cd6ef`、`11a6463`、`a4a3485`、`9623468`，详见下文补充记录；`b58d878` 保留本地标点开关，暂不移植。
- 本地已有对应实现：`fc95c50`、`676c879`、`a61bfde` 的 LLM 请求日志界面、HTTPX 请求日志钩子、任务上下文与翻译提示词已在 `025bd0b`/`024be00` 落地；本轮核对 `standard.md`/`reflect.md` 与上游一致，并清理 `single.md` 行尾空格

#### 筛选结论

- 属于当前旧架构、明确是 bugfix 且低风险的改动已在本轮落地：字幕解析/ASS 换行/翻译失败保护、API 配置规范化、子进程输出读取与 whisper-cpp 自动探测、纯音频信息、进度单调、下载文件名长度等。
- 后续若上游继续更新，优先按“bugfix > 小功能 > 重构”为标准筛选；涉及 `videocaptioner/core` 新路径的提交先对照本地 `app/core` 同名模块手工拆分。

### 2026-12-29 补充：缓存、公共 ASR 限流与警告清理

- `721a3c2`（适配到本地 SQLite `CacheManager`）：公共 ASR（`BcutASR`、`JianYingASR`）增加 12 小时滑动窗口限流，最多 100 次、累计音频时长 360 分钟；新增 `asr_rate_limit_records` 表记录调用时长，失败/超限时在 `BaseASR._check_rate_limit()` 抛出提示。
- ASR 缓存（`asr_cache`）增加 2 天过期，`get_asr_result` 命中过期记录时删除并返回未命中，`cleanup_old_cache` 同步清理过期 ASR 记录；`set_asr_result` 更新写入时间。
- 缓存键参数化：`BaseASR._get_key()` 默认包含词级时间戳标志（覆盖 `BcutASR`），`WhisperAPI._get_key()` 增加词级时间戳和 `base_url`；Qwen3/MOSS/FasterWhisper/WhisperCpp 原有参数键保留并核对；同一引擎修改语言、Prompt、VAD、时间戳等参数会重新转录。
- 设置页“保存配置”组新增“启用缓存”开关（对应 `Cache/CacheEnabled`，默认开启），全局控制 ASR、LLM 和翻译缓存；`main.py` 启动时同步开关状态，关闭后所有 `CacheManager` 读写和 ASR 缓存都绕过。
- 修复 `app/view/subtitle_style_interface.py` 中 ASS 样式字符串 `\q1` 的 `SyntaxWarning`（改为 `\\q1`）。
- LLM 请求日志界面、日志上下文和翻译提示词已在 `025bd0b`/`024be00` 落地，本轮复核并补齐 `SINGLE_TRANSLATE_PROMPT` 行尾空格清理。

### 2026-12-29 补充：LLM Agent Loop 校验反馈回迁与二次审计

- 纠正此前对 `74c9b52`/`e5cd6ef` 的判断：这两项只是调整新版 agent loop 的参数/日志，真正的校验反馈循环来自重构提交 `857d9d2`（后续 `596234e`、`2eecfa4` 又有调整）。本轮已将其单独拆出，适配本地 `app/` 结构：
  - `app\core\subtitle_processor\optimize.py`：`SubtitleOptimizer.agent_loop()`，最多 3 步；校验返回 JSON 的 key 完整性、反射结构；按字数和 `SequenceMatcher` 相似度（≤10 词阈值 0.3，其余 0.7）拦截过度改写，失败时把原回复和具体错误追加回对话重试；缓存带 `agent_v1_` 前缀且命中/写回前都会校验，只缓存通过校验的结果。
  - `app\core\subtitle_processor\split.py`（界面实际使用的断句路径）：`_split_with_agent_loop()`，最多 2 步；校验断句与原文相似度 ≥0.96、每段字数/词数不超限，失败后追加错误反馈要求输出完整带 `<br>` 文本；缓存同样校验并跳过无效结果。同步更新旧的 `split_by_llm.py` 备用实现。
  - `app\core\subtitle_processor\translate.py`（`OpenAITranslator`）：`_agent_loop()`，最多 3 步；校验翻译 JSON 为 dict、key 与原文完全匹配、反思模式必须含 `native_translation` 字段，失败反馈重试；校验缓存，最终失败仍保留单条翻译降级。
  - 新增 `tests\test_llm_agent_loop.py` 覆盖 key 缺失/多余、过度改写、断句改字/超长、翻译反思结构、最大步数、无效缓存忽略等 15 个用例。
- 二次只读审计 `df59289..95842ec` 中识别出的 4 项小候选已在后续“4 项小改及配套改动”中完成。

### 2026-12-29 补充：4 项小改及配套改动

- `8b1a347` 下拉框搜索自动完成：`app\components\EditComboBoxSettingCard.py` 加入 `QCompleter`（不区分大小写、包含匹配），`addItems` 同步更新 `self.items`，初始化/添加/重置选项后重建 completer。
- `fdab06b` 视频文件名上下文（仅字幕任务部分；同提交的 `rounded_renderer` 改动依赖未移植的新样式系统，跳过）：`app\thread\subtitle_thread.py` 优先用 `video_path`、否则用 `subtitle_path` 作为任务上下文文件名；在自定义提示词前注入文件名上下文，优化和翻译都会带上。
- `9e6843f` + `2eecfa4` 模型列表排序（实际来源是 `9e6843f` 的模型过滤/权重逻辑，`2eecfa4` 仅补充 Gemini 3 和豆包权重）：`app\core\utils\openai_utils.py`（原 `test_opanai.py`）提取 `get_model_weight`，权重为 `gpt-5/claude-4/gemini-2/gemini-3`=10、`gpt-4`=5、`deepseek/glm/qwen/doubao`=3；同时过滤 `tts/transcribe/realtime/embedding/vision/audio/search/text-/image/whisper/gpt-3.5/gpt-4-` 等非文本模型。
- `059d696` 版本检查重构（适配本地存储并兼容线上旧接口）：新增 `app\thread\version_checker_thread.py`，删除旧 `version_manager_thread.py`；`app\core\storage\models.py` 新增 `key_value_cache` 表，`cache_manager.py` 新增 `KeyValueCacheStore`/`get_version_state_cache()` 保存公告和版本已读状态（不随推理缓存开关关闭）。版本接口同时兼容新字段 `latest_version/update_required` 与线上仍在返回的旧字段 `version/force_update`、`history.available`，不再读取或执行远端 `update_code`；主窗口改为 `VersionChecker`，需要更新时提示并禁用主页/批量处理入口。
- 新增 `tests\test_ported_small_features.py` 覆盖模型过滤排序、键值缓存过期、版本接口新旧字段兼容/公告去重/无远端代码执行、文件名提示词拼接。

### 2026-12-29 补充：全量复核漏搬配套

对照 `upstream/master`（`95842ec`）最终文件重新核对已回迁/跳过提交及其后续历史，补齐以下此前漏掉的配套：

- `825e758` FasterWhisper 提示词参数：`faster_whisper.py` 的 `--prompt` 改为 `--initial_prompt`。
- `857d9d2`、`339646d`、`2995dcb`、`9e6843f` 的 LLM agent loop 配套：用上游最终版替换 `prompt.py` 的 `SPLIT_PROMPT_SENTENCE`、`OPTIMIZER_PROMPT`；优化上下文标签由 `<prompt>` 改为 `<reference>`，优化温度默认值由 `0.7` 改为 `0.2`；`split.py` 不再在合并后调用 `merge_short_segment()`。本地“语义断句/句子断句”选项属于本地保留功能，不按上游移除。
- `9900001` 多语言文本处理：新增 `app/core/utils/text_utils.py`，`split.py` 复用统一的 `is_space_separated_language()`、`count_words()` 和 `preprocess_segments()`，修正俄语、阿拉伯语等按空格分词语言的计数和补空格逻辑。
- `62e9840` 鲁棒性配套：`WhisperAPI._submit()` 增加接口返回字符串类型保护；`video_utils.py` 新增 `temporary_subtitle_file()` 上下文管理器，使用 `mkstemp` 生成唯一临时字幕并自动清理，替换固定 `temp_subtitle.{suffix}` 路径。
- `b38da06` 主程序启动时屏蔽 qfluentwidgets 广告输出；`clearSelection()` 本地原本只在合并/删除后调用，与上游最终一致，重译完成回调不额外调用。
- `b38a361` 同步 FasterWhisper、WhisperCpp、WhisperAPI、LanguageSettingDialog 的源语言说明文案为“音视频中说话的语言，默认根据前30秒自动识别”。
- `b528cac` 跨平台模型过滤：`platform_utils.py` 增加平台判断和模型可用性函数，`config.py` 的转写模型配置改用平台感知验证器，macOS 上隐藏 FasterWhisper 设置页；Windows 行为不变。
- `2eecfa4` 的断句警告“调整最大字数限制”提示后来在 `596234e` 已改为英文通用日志，不作为最终版功能补齐。
- 新增 `tests\test_backport_companions.py` 覆盖上述提示词/温度/标签、多语言计数和预处理、FasterWhisper 参数、WhisperAPI 类型保护、临时字幕清理、macOS 模型过滤；完整测试共 51 项通过。

### 2026-12-29 补充：跳过项及配套改动复核

- `3227f29` 英文翻译资源修正：本地 `resource\translations\VideoCaptioner_en_US.ts/.qm` 与 `3227f29^` 完全一致，原样应用该提交，修复损坏的 `已取消批量处理任…` 源字符串及两处 `Transcripe` → `Transcribe`；因同步脚本不包含 `resource\`，安装目录对应文件另行手工同步。
- `b58d878` 移除标点配置项：经确认保留本地“去除末尾标点符号”开关与 `needs_remove_punctuation` 配置字段，不采用上游“优化/翻译/重译始终去标点”的改动；优化后不额外去标点，翻译和选中行重译仍按开关执行。未复制该提交中误截断的 `LineEditSettingCard.py` import 和无关的“文稿提示”文案改动。
- `74c9b52`/`e5cd6ef` LLM 优化/断句反馈：主体已在上一轮 agent loop 回迁中覆盖；本轮补齐 `e5cd6ef` 的断句失败警告文案（`split.py` 与备用 `split_by_llm.py`），`platform_utils.py` 本地原本已是 logger，`optimize.py` 无调试 `print(messages)`。
- `11a6463` macOS WhisperCpp GPU：本地对应 `app\core\bk_asr\whisper_cpp.py`，仅在 `sys.platform != "darwin"` 时追加 `--no-gpu`；Windows 行为不变，macOS 不再强制禁用 GPU。`b6e6a5a` 的 `language or "auto"` 本地已有；`596234e` 的日志级别调整未搬。
- `a4a3485` + `9623468` + `0a0708a` 断句中间文件清理：`app\thread\subtitle_thread.py` 删除 `output_name`/`split_path` 定义、断句后的 `asr_data.save(save_path=split_path)` 以及遗留的 `【智能断句】` 清理分支，不再生成额外的 `【断句字幕】` 文件；本地原有注释掉的 ASS 保存保留不动。
- 新增 `WhisperCppPlatformTest` 覆盖 macOS/非 macOS 的 `--no-gpu` 参数判断。

### 2026-12-29 补充：第三次只读复核与遗漏补齐

- 复核确认此前按单个提交判断仍漏掉 `86c3834`、`05bf420` 和 `adc10ef` 的部分配套，现已补齐：
  - `86c3834`：`app/core/utils/video_utils.py` 软字幕 `subprocess.run` 增加 `check=True` 和 `CalledProcessError` 日志/抛出；`app/view/transcription_interface.py` 转录进度圈开始归零、错误/完成/重置时隐藏，错误时恢复 `is_processing=False`；`app/view/subtitle_interface.py` 优化/重译进度条增加 `resume()`、完成 `setValue(100)`、取消 `resume()`；`app/view/video_synthesis_interface.py` 合成开始 `reset()`、完成 `setValue(100)`；`app/config.py` 调整 `PATH`，使 `resource/bin` 优先于 `Faster-Whisper-XXL`。
  - `05bf420`：`app/core/utils/platform_utils.py` 增加 `reveal_in_explorer()`；字幕保存成功后定位文件；日志窗口改用 `reveal_in_explorer()`；字幕、转录、视频合成、字幕样式和模型设置页统一使用 `open_folder()`。
  - `adc10ef`：`platform_utils.py` 补充 `open_file()`、`get_subprocess_kwargs()`；`file_download_thread.py` 改用统一辅助函数；本地自定义 `LocalASRInfoWidget` 的打开目录也改用 `open_folder()`。
- 新增 3 个回归测试，覆盖软字幕失败抛错、`reveal_in_explorer` Windows 参数和 `get_subprocess_kwargs`。
- 本地桥接界面适配：提取共享组件 `app/components/SearchableComboBox.py`（`SearchableComboBox` = `EditableComboBox` + `QCompleter`，`SearchableComboBoxSettingCard` 用于枚举模型卡片）。Qwen3/MOSS 的 `ModelSelectSettingCard` 使用 `SearchableComboBox`，模型与对齐模型下拉框支持按名称输入搜索，只有选中有效候选项才写入完整路径，失焦或回车输入无效时恢复当前有效项；FasterWhisper/WhisperCpp 的模型下拉框改用 `SearchableComboBoxSettingCard`，只允许选择已下载模型且仅写入有效枚举值，并在过滤未下载模型后刷新补全候选；清理 FasterWhisper/WhisperCpp/TranscriptionSettingCard 中未使用的 `EditComboBoxSettingCard` 导入。`ASR_LANGUAGE_CAPABILITIES` 显式补充 Qwen3-ASR/MOSS-Transcribe 条目，Qwen 源语言说明文案同步为“音视频中说话的语言，默认根据前30秒自动识别”。`8b1a347` 的可编辑下拉框搜索仍只作用于原有两个使用 `EditComboBoxSettingCard` 的模型选择框，不代表全局设置搜索框。

### 2026-12-29 补充：字幕样式系统（ASS + 圆角背景）回迁

对照 `upstream/master`（`95842ec`）移植字幕样式子系统，适配本地 `app/` 结构，不引入上游 `videocaptioner/` 整体重构：

- 新增 `app\core\subtitle\`：`style_manager.py`、`styles.py`、`font_utils.py`、`text_utils.py`、`ass_utils.py`、`ass_renderer.py`、`rounded_renderer.py`、`__init__.py`。`style_manager` 统一 JSON 样式读写并兼容旧 `.txt` 预设（当前内置 `.txt`：`default/毕导科普风/番剧可爱风/竖屏`，新预置：`ass-default/ass-anime/ass-vertical/rounded-default`）。
- `app\core\entities.py` 新增 `SubtitleLayoutEnum`（从 `common/config.py` 移入并保持兼容导出）和 `SubtitleRenderModeEnum`；`ASRData.to_ass()` 接受布局枚举或本地中文字符串。
- `font_utils.py` 修复 Windows 下 PIL 无法按字体族名直接加载系统字体的问题：增加系统字体扫描缓存 `resolve_font_path()`、常见中文字体别名映射（如微软雅黑/黑体/宋体），并优先以内置字体路径回退，避免旧样式字体导致圆角渲染变成默认点阵字体。
- `app\config.py` 增加 `FONTS_PATH`；`resource\fonts` 加入 `NotoSansSC-Regular.ttf`（内置后备字体），`resource\subtitle_style` 加入四个 JSON 预设；`requirements.txt` 增加 `pillow>=12.0.0`、`fonttools>=4.61.1`，并已安装到 `C:\Tools\VideoCaptioner\runtime`。
- 视频合成：`SynthesisConfig` 增加 `use_subtitle_style/render_mode/subtitle_layout/ass_style/rounded_style`；`TaskFactory` 新增 `get_rounded_style()`（优先读取当前选中的圆角 JSON 样式）并在 `create_synthesis_task` 注入样式；`video_utils.add_subtitles_with_style()` 按模式分派 `render_ass_video` / `render_rounded_video`；`VideoSynthesisThread` 仅在启用样式且非软字幕时走新渲染路径，原有软字幕/无样式硬字幕路径保持不变；`VideoSynthesisInterface` 增加“使用样式”开关、“渲染模式”下拉并与软字幕互斥，`signal_bus` 增加对应同步信号。
- 样式设置页：`app\view\subtitle_style_interface.py` 适配本地 MySettingCard，增加渲染模式切换、圆角背景参数组（字体/字号/背景色含透明度/文字颜色/圆角/内边距/底部边距/行间距/字符间距）、JSON 保存与旧 `.txt` 读取；修改旧 `.txt` 预设时自动迁移保存为 `ass-<name>.json`；预览按模式调用 `render_ass_preview` / `render_preview`；圆角参数同步写入 `rounded_bg_*` 配置。
- 同步脚本 `scripts\sync-to-installed.ps1` 增加 `resource\subtitle_style` 与 `resource\fonts` 同步，保证安装目录拿到 JSON 预设和字体资源。
- 新增 `tests\test_subtitle_style.py` 覆盖 JSON/旧 `.txt` 样式加载、样式往返序列化、字体解析、圆角预览生成、布局枚举转 ASS；全量 62 项测试通过，另做短测试视频的 ASS / 圆角背景合成冒烟验证。

### 2026-12-30 选择性回迁 2.0 优先项

上游 `v2.0.0` 是一次架构重写（`videocaptioner/cli|core|ui`、新工作台 UI、配音/OCR/实时字幕等），本地仍基于旧 `app/` 结构，不整体 merge/rebase；本轮只回迁适用于旧结构的优先修复，本地提交 `d348e0b`：

- `0a92771` Bing 免费翻译：本地 `app/core/subtitle_processor/translate.py` 改为抓取 `bing.com/translator` 的 IG/IID/防滥用 key、token，再 POST `ttranslatev3`；支持 `www.bing.com` 失败时回退 `cn.bing.com`，token 过期自动刷新；同时给 Bing/Google/DeepLX 增加空译文不写缓存保护。当前网络对本机请求 `ttranslatev3` 返回 403，属于外部风控/出口限制。
- `785d7e6` LLM 优化校验：`app/core/subtitle_processor/optimize.py` 改为逐行校验、仅重试未通过行；增加词级新增内容比例上限 `15%`；401/402/403、余额不足、鉴权失败等立即抛出 `LLMFatalError` 中止，不再整批重试。
- `acf9ea8` 双语行序与圆角长视频：`app/core/bk_asr/asr_data.py` 新增 `resolve_layout_from_file()`，从字幕文件读回双语行且布局为“译文在上”时归一为文件行序；`app/thread/video_synthesis_thread.py` 的样式合成路径使用解析后的布局；`app/core/subtitle/rounded_renderer.py` 批量由 50 改为 150、每批后删除上一批中间文件、ffmpeg 失败时把 stderr 尾部写入异常。
- `64709ec` 字幕解析：只吸收“同语种原文/校订稿双轨”判断（忽略标点空白后的相似度 ≥0.55），保留本地轻量语言检测和混合块兼容，不替换为上游依赖 `langdetect` 的整套 `srt_parser.py`。
- `892474b` LLM 翻译语言枚举：本地传给 `OpenAITranslator` 的 `target_language` 已是字符串，不存在 `TargetLanguage.X` 枚举渲染问题，无需移植。
- 测试与验证：更新 `tests/test_asr_data.py`、`tests/test_llm_agent_loop.py`，新增 `tests/test_translate.py`、`tests/test_rounded_renderer.py`；8 个测试文件全量通过；同步到 `C:\Tools\VideoCaptioner` 后完成安装版路径导入、主窗口启动、真实 ffmpeg 圆角字幕渲染冒烟验证。

### 2026-12-30 选择性回迁 2.0 第二批：翻译/字幕样式/下载

- `0a4515d` Google 翻译：本地 `GoogleTranslator` 改为优先请求 `translate.googleapis.com/translate_a/single`（gtx JSON），失败回退 `translate.google.com/m`；使用现代浏览器 UA，空结果/错误不写缓存。该提交里 Edge TTS、CLI、配音等改动不搬。代理下实测返回译文，直连会被当前网络重置。
- `086c742` + `56398ae` + `8b7934d` 字幕样式核心：
  - `SubtitleStyle` 增加 `max_width`（宽度百分比）、`align`（left/center/right）、`line_gap`（双语主副行额外间距），`SecondaryStyle` 增加独立 `bold`；旧 JSON 缺字段时使用默认值，旧副字幕沿用主字幕加粗。`to_ass_string` 输出对齐、左右边距和独立副字幕加粗，去掉多余 `\q1`。
  - `render_ass_video` / `render_ass_preview` 按短边缩放字号、按画宽缩放左右边距，`asr_data.to_ass` 通过上行 `MarginV` 应用 `line_gap`；`SynthesisConfig`、`TaskFactory`、`video_synthesis_thread`、`video_utils` 透传；圆角渲染器支持最大宽度与左右/居中对齐，并修复复制调用方 `rounded_style` 字典的副作用。
  - 样式设置页新增“最大宽度/水平对齐/主副行间距/副字幕加粗”控件，保留本地原有页面布局，不搬 `086c742` 的整页 UI 重设计；`load_style` 校验样式模式，`TaskFactory` 和样式页加载失败回退默认样式。
  - 新增 `app/core/subtitle/preview_cache.py` 内容寻址预览缓存（最多 24 张），样式预览首屏立即渲染 + 连续调整 120ms 合并防抖，忽略过期预览结果；圆角预览直接写缓存文件，不再遗留临时 PNG。
  - `bd12b27` 的新版样式注册表/资源目录重构与 `e3aeaa5` 像素宽度换行重构未整搬，前者与本地平铺样式不兼容，后者留待下一批单独处理。
- `2a2f8fe` 下载部分：
  - 新增 `app/core/download/bilibili.py`：匿名领取 buvid3/buvid4，解析 b23.tv/BV/av/分P，调用 `web-interface/view` + `player/playurl` 获取 MP4 直链，主 CDN 失败自动切换 `backup_url`。
  - `app/thread/video_download_thread.py` 给 yt-dlp 注入匿名 buvid；捕获 B 站 412/403 后改走 API 回退；补充 `noplaylist`、超时/重试、`writesubtitles`、合并提示、TED/YouTube 403 兼容重试；字幕 sidecar 只认 srt/ass/vtt（忽略 `.danmaku.xml`），修正语言匹配与直链重下逻辑。上游完整 `core/download` 下载引擎不搬。
- 测试与验证：更新 `tests/test_translate.py`、`tests/test_subtitle_style.py`，新增 `tests/test_download.py`；全量 9 个测试文件通过；同步到 `C:\Tools\VideoCaptioner` 后完成哈希校验、安装版导入、真实 ffmpeg ASS 预览/视频合成冒烟、主窗口启动验证；B 站公共 API 实测可取得视频信息和直链。

### 2026-12-30 选择性回迁 2.0 第三批：像素宽度断行

- `e3aeaa5` 字幕像素宽度换行重构（适配本地旧 `app/` 结构；短边缩放、`max_width`/`align`、预览缓存已在上一批落地）：
  - `font_utils.py` 的 ASS/PIL 字号换算比改为从 `get_font()` 实际加载到的字体文件读取 metrics，不再按字体家族名 glob 文件名；修复家族名与文件名不同时误用默认 1.448 导致低估文本宽度的问题。
  - `subtitle/text_utils.py` 重写为统一 token 断行：以 PIL 实测像素宽为准，先贪心求最少行数、再在行数内平衡；CJK 逐字可断、西文单词不拆、超长 URL 硬切，避头尾标点不落行首/行尾；字符间距计入测量。
  - `subtitle/ass_utils.py` 的 ASS 自动换行覆盖 CJK、西文、混排，可用宽度按 `PlayResX - MarginL - MarginR` 计算并尊重 Dialogue 行边距覆写（0 回退样式边距），预留 2% 安全余量；已有 `\N` 或 `{\...}` 样式标签的文本不处理。
  - `subtitle/rounded_renderer.py` 行高统一用固定模板串 `"测试Ag"` 测量，与块高估算一致；断行测量与绘制都计入 `letter_spacing`，圆角气泡宽度不超出 `max_width`。
  - 旧版入口 `app/core/utils/ass_auto_wrap.py` 改为委托 `app/core/subtitle/ass_utils.py`，默认硬字幕和旧预览路径也使用同一套像素断行。
- 测试与验证：更新 `tests/test_subtitle_style.py`，新增 `tests/test_text_wrap.py`（12 项）；全量 10 个测试文件共 112 项通过；同步到 `C:\Tools\VideoCaptioner`（5 个文件）并校验哈希；安装版运行时在 1080x1920 / 1920x1080 下对中文、英文、混排、URL 做 ASS 与圆角预览共 16 项、ASS/圆角/旧硬字幕视频合成 3 项，检查输出帧边缘无高亮溢出像素。

### 2026-12-30 选择性回迁 2.0 第四批：小修合集

- `0a4515d` 剩余 ASR/翻译部分：WhisperAPI 兼容只返回顶层 `text`/`usage.seconds` 的 OpenAI 兼容端点并兜底单段；优先使用 `words` 字级时间戳；上传 WAV 字节时改用 `audio.wav` 与 `audio/wav`；并行翻译把空译文计入失败率，并让报错带上 `last_error`。
- `2a2f8fe` 文本切分：拉丁连字符复合词与数值范围（`GPT-4`、`well-known`、`20-50`）保持完整，覆盖 `split_to_word_segments` 和空格语言判定。
- `0b59bfb` 日志窗口：日志文件改为二进制按末尾读取，`errors="replace"` 解码；追加日志一次性插入并刷新位置；文件打不开时不再二次访问空句柄；修复无轮转大日志打开卡顿和逐行 repaint 开销。
- `08e6348` 子进程解码：`whisper_cpp.py` 与 `subprocess_helper.py` 的文本管道补 `errors="replace"`。
- `7ab1858` Windows 入口：`main.py` 在 Windows 上统一为 `subprocess.Popen` 注入 `CREATE_NO_WINDOW`，避免打包版运行时子进程闪控制台窗口。
- 测试与验证：更新 `tests/test_backport_companions.py`、`tests/test_translate.py`；全量 10 个测试文件共 117 项通过；同步到 `C:\Tools\VideoCaptioner`（8 个文件）并在安装版运行时验证 WhisperAPI、连字符切分、非法 UTF-8 子进程输出、日志窗口非 UTF-8/缺失文件场景；真实启动安装版主窗口成功并关闭无残留。

### 2026-12-30 选择性回迁 2.0 第五批：单遍圆角合成与字幕渲染加固

- `2a2f8fe` 圆角字幕单遍合成（适配本地 `app/` 结构，保留 `reference_height` 参数和竖屏短边缩放）：
  - `app/core/subtitle/rounded_renderer.py` 移除 `BATCH_SIZE = 150` 的多批链式重编码：每条字幕先渲染透明 PNG 并记录 bbox，取共同字幕垂直带（偶数像素对齐）裁剪后，用 FFmpeg `concat` demuxer 生成按时间轴连续排列的透明叠层流，通过单个 `overlay=0:{band_top}:eof_action=pass:shortest=0` 滤镜一次编码完成。空档插入透明帧，重叠字幕按激活集合预合成并缓存；输出 `libx264`/`yuv420p`、音轨 `copy`，mp4/mov/m4v 追加 `faststart`。
  - 本地额外优化：全帧 PNG 先写入临时目录再裁剪并立即删除，避免长字幕列表把所有 RGBA 画布同时留在内存；探测不到视频时长时不传 `-t`，用字幕末尾后 1 秒作为时间轴上界，避免输出截断或字幕丢失。（该全帧落盘方案已在 2026-12-31 改为两遍内存渲染直接裁剪，见下文）
  - 抽出 `_run_ffmpeg_overlay()`：逐行读取 stderr 解析 `time=` 并回调 30%→99%→100%，失败时异常带 FFmpeg 退出码与 stderr 尾部，回调异常或中断时终止子进程。
- `320c1c8` 字幕渲染收尾加固：
  - `app/core/subtitle/ass_renderer.py` 增加 `ffmpeg_supports_ass_filter()` 预检：FFmpeg 不带 libass 的 `ass` 滤镜时，在合成前抛出明确提示（安装带 libass 的完整 FFmpeg，或在字幕样式里切换为圆角背景）；抽出 `_run_ffmpeg_with_progress()` 统一进度解析与失败日志（带返回码和 stderr 尾部，异常终止子进程）；默认预览背景改由 PIL 生成 `default_bg.png`，不再调用 ffmpeg lavfi；路径转义集中到 `_filter_path()`；补充 `errors="replace"` 和 Windows 不弹窗标志；预览缓存键加入 `reference_height`。
  - `app/core/subtitle/ass_utils.py` 按上游精简 `AssStyle` 为断行所需字段，重写 `parse_ass_info()`：样式区段用 `(?=^\[|\Z)` 收尾、按 `Format` 行字段索引解析、`Fontsize`/`MarginL`/`MarginR` 支持浮点字符串（如 `54.0`），缺字段或非法值回退默认；`wrap_ass_text()`/`auto_wrap_ass_file()` 行为不变。
  - 本地保留 `reference_height` 与 `_check_cuda_available()` 实现，不引入上游新的 `videocaptioner.core` 路径和媒体探测模块。
- 测试与验证：更新 `tests/test_rounded_renderer.py`，新增 `tests/test_ass_renderer.py`；全量 11 个测试文件共 134 项通过。同步到 `C:\Tools\VideoCaptioner`（3 个文件）后，在安装版运行时用真实 FFmpeg 验证：ASS 滤镜预检、4 秒带音轨视频的重叠/空档/双语圆角单遍合成（时长 4.000 秒、音轨保留、重叠帧合成、空档无字幕、字幕带外无溢出）、ASS 合成进度、160 条字幕跨旧 150 分批阈值的单遍合成（时长 5.000 秒）；重跑既有 19 项预览/合成回归全部通过。

## 选择性回迁上游的工作流

### 1. 确认工作区干净并更新上游引用

```powershell
$repo = 'C:\Projects\VideoCaptioner'
git -C $repo status --short --branch
git -C $repo -c http.proxy=http://127.0.0.1:7897 fetch upstream --tags
```

### 2. 查看候选改动

```powershell
# 相邻上游版本之间的提交（推荐）
git -C $repo log --oneline --decorate v1.4.1..v1.4.2

# 最近正式版之后的未发布提交
git -C $repo log --oneline --decorate v1.4.2..upstream/master

# 只看某个路径的改动（重构后的路径使用 videocaptioner/...）
git -C $repo log --stat v1.4.1..v1.4.2 -- videocaptioner/core

# 对比两个版本的目录差异
git -C $repo diff --stat v1.3.3 v1.4.2

# 查看某个提交的具体修改
git -C $repo show <commit> --stat
git -C $repo show <commit> -- <path>
```

### 3. 选择性移植

- 先用 `git show <commit>` 确认改动文件路径。若正好是本地现有的 `app\...` 路径且本地未大改，可尝试 `git cherry-pick -x <commit>`；上游 `v1.4.x` 重构后的提交使用 `videocaptioner\...` 路径，需手动移植到当前 `app\` 对应文件。
- 上游 `v1.4.x` 做了目录重构（`app\` 迁到 `videocaptioner\ui\` 和 `videocaptioner\core\`），不能直接整体 merge/rebase。遇到路径迁移的提交，用 `git show v1.4.2:<new_path>` 对照新文件，把需要的 hunks 手动移植到当前 `app\` 结构。
- 涉及本地 ASR 桥接改动过的文件时，先对照 `git diff v1.3.3..HEAD -- <file>`，避免覆盖本地定制。
- 建议每次回迁在临时分支进行并验证后再合回 `local-bridge`：

```powershell
git -C $repo switch -c port/<topic>
# cherry-pick 或手动修改并提交
git -C $repo switch local-bridge
git -C $repo merge --ff-only port/<topic>
```

### 4. 本地验证与同步

```powershell
# 语法/导入检查示例（使用安装目录的 runtime，不写入字节码）
& C:\Tools\VideoCaptioner\runtime\python.exe -B -c "import sys; sys.path.insert(0, r'C:\Projects\VideoCaptioner'); import app.common.local_paths"

# 预览并同步到安装目录
& C:\Projects\VideoCaptioner\scripts\sync-to-installed.ps1 -DryRun
& C:\Projects\VideoCaptioner\scripts\sync-to-installed.ps1
```

如果改动涉及 `prep\` 或 `main.py` 之外的内容（例如 `resource\` 的多语言资源），按需手动处理，不要直接整目录覆盖。

### 5. 提交与推送

```powershell
git -C C:\Projects\VideoCaptioner push origin local-bridge
```

回迁完成后可再打一个本地基线标签（例如 `local-YYYY-MM-DD`）并推送，方便以后对比上游。

## 2026-12-30 硬字幕 OCR 桥接

- 选择性移植上游 `f620e45` / `v2.0.0` 的硬字幕提取核心与界面思路：抽帧（`app\core\hardsub\frames.py`）、字幕区域自动检测（`region.py`）、变化检测与去重合并（`pipeline.py`）、`extract-hardsub` CLI 和“硬字幕提取”页面。
- OCR 引擎没有引入 RapidOCR/ONNX Runtime，而是新增 `app\core\ocr\paddle_bridge.py`，按 JSON-lines 调用本机 `C:\AI\Paddle-OCR\bridge.py` 的 PP-OCRv6（模型不复制、不放进安装目录）；`PADDLE_OCR_HOME` 可覆盖项目目录。
- 安装版运行时新增依赖 `numpy`（`runtime\python.exe -m pip install numpy`）；Paddle-OCR 的模型与虚拟环境仍留在原项目目录。
- `extract-hardsub` 默认自动检测字幕区并输出 `{stem}.hardsub.srt`；`--roi` 手动区域时所见即所得，不做居中/字号过滤。
- 抽帧时间戳改用 ffmpeg `showinfo` 返回的真实 PTS，修复 VFR / 非整数帧率视频长片后半段越跑越早的问题；字幕文本补汉英边界空格；GUI 提取完成后自动保存原视频目录的 `{stem}.hardsub.srt`，编辑后 1 秒防抖回写，关闭前强制落盘，同时仍可继续校对和另存导出。
- 后续收尾：硬字幕结果按钮“送入字幕优化 / 翻译”；硬字幕提取页右上角可查看并选择 Paddle-OCR 项目目录（选择视频与预览区左对齐，OCR 目录与右侧设置区对齐）；识别语言支持中/英/日文（PP-OCRv6）及韩文（PP-OCRv5，首次按需下载）；批量处理新增“硬字幕提取”任务类型（自动区域检测，标准抽帧，输出视频旁 `.hardsub.srt`）。
- 抽帧改为后台线程预读 + 有界队列，让 ffmpeg 解码与 OCR 重叠（本地 12 秒 1080p 合成片热跑约 3.15s→2.9s）；实测 CUDA/D3D11 硬解因下载回 CPU 更慢（0.40–0.63s vs 软件 0.30s）未采用；双 OCR 桥接进程并发 40 帧 OCR 约 2.68s→1.79s（约 1.5 倍，额外约 1GB 内存/份）保留为后续可选方案，默认仍单进程。
- 识别语言下拉精简为“中文 / 英文 / 日文（PP-OCRv6）”（含繁体中文）和“韩文（PP-OCRv5）”两项；移除启动时自动版本检查及新版本/公告弹窗。
- 硬字幕提取新增 OCR 并发进程（`1` / `2`，默认 `2`）：识别阶段按批次把 OCR 帧分发到两个独立的 Paddle-OCR 桥接进程并发处理，再按原始帧顺序合并时间轴；单文件页、批量硬字幕提取和 CLI `--ocr-workers` 均支持。

## 2026-12-31 下载引擎回迁与运行时依赖升级

- 安装版运行时升级：`yt-dlp` 2025.1.26 → 2026.12.12、`requests` 2.32.3 → 2.34.2、`urllib3` 2.2.3 → 2.8.1、`certifi` 2024.8.30 → 2026.11.20；`requirements.txt` 补充 `yt-dlp>=2026.6.9` 与 `requests>=2.34.2`。Python 运行时保持 3.13.15，其余界面/SDK 大版本未动。
- 选择移植上游 `a566009` / `v2.0.0` 的下载核心（不搬运行时依赖安装体系）：
  - 新增 `app\core\download\net.py`：按站分流代理（B 站强制直连、其他站点沿用系统代理）、`cookies.txt` 失效时按本机 Chrome/Edge/Brave/Firefox/Safari 登录态回退并记住上次成功浏览器、ANSI 清理与友好错误提示。
  - 新增 `app\core\download\media.py`：无 Qt 的 `MediaDownloader`，承载 yt-dlp 下载、TED 403 改 HLS、YouTube 403 改 android 播放端、B 站匿名 buvid 与 API 回退、字幕直链按站代理重下；保留本地按标题建子目录、`subtitle/【下载字幕】` 布局和四元组返回契约。
  - `app\thread\video_download_thread.py` 改为仅做 Qt 信号转发；CLI `download` 直接调用核心引擎，与界面共用同一实现。
- 测试与验证：`tests\test_download.py` 扩展至 27 项（代理分流、浏览器登录态阶梯、友好报错、站点回退、核心引擎），全量测试同步执行；同步安装版后验证运行时导入与真实下载/解析。

## 2026-12-31 配音 TTS 回迁（核心 + CLI + Edge/本地 IndexTTS）

- 选择性移植上游 `v2.0.0` 配音管线的核心思路（不搬 SiliconFlow/Gemini 与 2.0 整套音色库 UI）：
  - 新增 `app\core\dubbing\`：`subtitle_parser.py`（SRT/ASS/VTT/JSON，识别 `[Alice]`、`Alice:`、`【小明】` 说话人标签）、`rewriter.py`（可选 LLM 压缩过长台词）、`audio.py`（FFmpeg 解码/编码、活动语音 RMS 归一、软限幅、atempo 变速拼装、混音/侧链闪避与原声替换合入视频）、`pipeline.py`（并行合成、分段缓存、时长贴合、报告输出）。
  - 新增 `app\core\tts\`：`edge.py` 封装 `edge-tts`（免费在线、18 个内置中/英/粤/台常用音色、3 次重试）；`index_tts.py` + `index_tts_bridge.py` 通过 JSON-lines 常驻子进程桥接本机 `C:\AI\Index-TTS` 的独立 `.venv`（不把 PyTorch/IndexTTS 装入安装版运行时），默认 IndexTTS 2.5，支持 2.0 切换与 ZH/EN/JA/ES/AR。
- CLI 新增 `dub` 子命令，支持 Edge 与本地 IndexTTS、时长贴合/关闭、原声混合/替换、`--original-volume`、LLM 改写开关、`--no-cache` 等；默认输出源文件旁 `.dubbed.wav`，提供 `--video` 时另生成 `.dubbed.mp4`。
- GUI 新增“配音”页（沿用现有深色卡片与字体风格，不照搬 2.0 UI）：字幕/视频选择、提供商切换、Edge 音色下拉、本地参考音频/IndexTTS 目录/语言/模型版本、试听播放、时长贴合、原声混音与音量、LLM 改写、进度条与输出目录入口；设置持久化在 `[Dubbing]` 配置节。
- 安装版运行时新增依赖 `edge-tts>=7.0.0`；`requirements.txt` 同步补充。新增 `tests\test_dubbing.py` 12 项测试；实际验证 Edge TTS 带视频配音（含 mux）与本地 IndexTTS 2.5 克隆合成。

## 2026-12-31 配音补齐：多说话人、云端提供商与高级参数

- 新增云端 TTS：`app\core\tts\siliconflow.py`（SiliconFlow CosyVoice2，/audio/speech，8 个预设音色，参考音频上传获得 URI 并缓存到 `AppData/cache/tts_voice_uris.json`，支持 `<|endofprompt|>` 风格提示、speed/gain）和 `app\core\tts\gemini.py`（Gemini `generateContent` 音频输出，30 个预置音色，解析 base64 PCM/24kHz 封装 WAV，3 次重试、风格提示、增益后处理；不支持克隆）。
- `DubbingConfig` / `SpeechProviderConfig` 增加 api_key、base_url、model；`build_dubbing_config` 支持 `siliconflow`、`gemini`，按提供商持久化音色/参考音频/克隆文本和 API 配置，合并说话人配置；`DubbingPipeline` 为云端提供商并行合成，IndexTTS/Gemini 的全局语速用 atempo 后处理。
- 多说话人：字幕解析的说话人标签映射到 `SpeakerProfile`；配音页新增“多说话人配音”卡片，按字幕自动列出角色，IndexTTS 每个角色可单独选参考音频，Edge/SiliconFlow/Gemini 可单独选音色，留空沿用默认；配置按提供商保存到 `[Dubbing] SpeakerProfiles`。CLI 新增 `--speaker-voice`、`--speaker-style`、`--speaker-clone`。
- 参考音频检查与试听：IndexTTS / SiliconFlow 参考音频框下方显示时长与 5～15 秒建议，提供“试听参考音频”按钮；时长用 ffmpeg 头信息探测，不整段解码。
- 高级参数：配音页与 CLI 新增 `--speed`（0.5～2.0）、`--gain`（-10～10 dB）、`--style-prompt`、`--audio-mode replace|mix|duck`（配音时侧链闪避原声）以及云端 `--api-key` / `--api-base` / `--model`、`--clone-text`。
- 测试与验证：`tests\test_dubbing.py` 扩展到 27 项（多说话人映射、云端配置、SiliconFlow 请求/克隆、Gemini PCM 封装与克隆拒绝、全局语速、CLI 参数、参考音频时长探测）；离屏验证配音页四个提供商面板与说话人列表。

## 2026-12-31 音色预设、通用音色设计与配音页整理

- 预设音色目录：`app\common\local_paths.py` 新增 `get_voice_presets_dir()`，默认指向程序目录下 `voice_presets`（可用 `VIDEO_CAPTIONER_VOICE_PRESETS_DIR` 覆盖）；`app\core\dubbing\voice_presets.py` 提供列出、名称清理、复制保存/覆盖、预设路径判断。安装版的 `voice_presets` 不属于同步脚本管理范围，更新程序不会清理用户音色。
- 参考音频控件改为 `VoicePresetCombo`（`app\components\VoicePresetCombo.py`）：下拉读取预设目录，支持拖入外部音频与底部“浏览其他音频…”；配音页 IndexTTS / SiliconFlow 参考音频及多说话人参考音频共用。参考音频和 SiliconFlow 克隆文本不再写入持久配置，启动时默认清空；预设文件通过“保存为预设”手动存入目录。
- 通用音色设计：新增 `app\core\voice_design\`（`VoiceDesignEngine` 抽象、注册表 `list_voice_design_engines/get_voice_design_engine/release_voice_design_engines`，以及首个引擎 `qwen3_tts_voicedesign`）。Qwen3-TTS 通过 `qwen3_tts_bridge.py` 使用 `C:\AI\Qwen3-Audio\.venv` 子进程加载 VoiceDesign 模型，不向安装版运行时引入 PyTorch；后续其他音色设计模型只需实现同一接口并注册。新增 `app\view\voice_design_dialog.py` 与 `app\thread\voice_design_thread.py`：填写音色描述/试听文本/语言生成试听音频，满意后手动点击“保存为预设”，不自动保存；关闭弹窗会释放模型显存。
- 配音页整理：声音设置合并为“配音引擎与默认音色”卡片，参考音频行带试听/保存预设，通用工具行提供“设计新音色…”“打开预设音色目录”；“多说话人配音”仅在字幕检测到说话人标签时出现并默认折叠，“高级设置”默认折叠并显示当前语速/原声模式摘要；IndexTTS 目录收进带提示的运行设置行。
- 硬字幕提取页小幅整理：识别设置各行的标签统一宽度与对齐，并在字幕区域前增加分组间距，不改变结果表高度与整页滚动行为。
- 测试与验证：新增 `tests\test_voice_design.py` 8 项测试（预设目录/保存/名称清理、引擎注册与 Qwen3 运行时就绪检查）；全量 214 项测试通过；真实调用本机 Qwen3-TTS 生成试听 WAV 成功（首次含加载约 55 秒）；离屏验证预设下拉、说话人显示和音色设计弹窗。

## 2026-12-31 配音页文本朗读与 TXT

- 配音页顶部新增“字幕配音 / 文本朗读”模式切换。文本朗读支持直接粘贴多行文本或读取 TXT（UTF-8 / UTF-16 BOM / GB18030），也可以把 TXT 拖入页面或从“选择字幕”中直接选入；文本模式隐藏字幕/视频文件区和多说话人卡片，并隐藏时间轴贴合、LLM 改写、混音/闪避等视频相关高级选项。
- `DubbingPipeline.run_text()` 将整段文本作为一次合成请求原样交给所选引擎（含 IndexTTS 克隆），不按句号/换行/空行拆段，不添加额外停顿，只输出 WAV 音频、不做视频合入；`DubbingTask` 增加可选 `text_content`，`DubbingThread` 据此走文本管线。输出默认保存到桌面 `文本朗读_时间戳.wav`，也可指定路径；读取 TXT 时默认输出到 TXT 旁 `{原名}.tts.wav`。
- 文本模式复用现有配音引擎/音色/参考音频/语速/音量设置与试听功能；完成后状态与提示显示“朗读音频已生成”，并支持打开输出目录。
- 测试与验证：`tests\test_dubbing.py` 新增整段单次调用、空文本拒绝与 WAV 后缀归一 2 项测试，全量 216 项通过；离屏验证模式切换、选项显隐、TXT 读取与任务构造；真实调用本机 IndexTTS 2.5 以多段文本整段合成成功（无拆段，输出约 8.9 秒）。

## 2026-12-31 配音新增 OpenAI 兼容 TTS 接口

- 新增 `app\core\tts\openai_tts.py`（`OpenAITTSSynthesizer`）：POST `{接口地址}/audio/speech`，请求体包含 `model` / `input` / `voice` / `response_format` / `speed`；支持 OpenAI 及第三方兼容服务，接口地址填到 `/v1` 或完整 `/audio/speech` 均可。默认 `https://api.openai.com/v1`、模型 `tts-1`、音色 `alloy`；API Key 可留空（自建兼容服务），也支持环境变量 `OPENAI_API_KEY` / `OPENAI_TTS_API_KEY`。4xx 立即报错，5xx/网络错误重试一次；不支持声音克隆。
- 配音页引擎下拉新增“OpenAI 兼容 TTS”，面板提供 API Key、接口地址、模型、音色（可编辑下拉，支持预设 `alloy/ash/ballad/coral/echo/fable/nova/onyx/sage/shimmer/verse` 及手输自定义音色）；支持试听、多说话人（每个角色可单独指定音色）、文本朗读与字幕配音，语速作为 `speed` 参数传入接口；风格提示仅对 SiliconFlow / Gemini 生效。
- 配置新增 `[Dubbing] OpenAiApiKey / OpenAiApiBase / OpenAiModel / OpenAiVoice`；`build_dubbing_config`、`DubbingConfig` 与缓存哈希均纳入 `openai` 提供商；CLI `dub --provider openai` 支持 `--api-base` / `--model` / `--voice` / `--api-key`。
- 测试与验证：`tests\test_dubbing.py` 新增 5 项（请求体/响应写盘、完整 endpoint/自定义音色/无 Key、克隆拒绝与 401 错误、配置默认值与别名归一、工厂/CLI 选项），全量 221 项通过；离屏验证配音页面板、音色映射、多说话人自定义音色与配置构造；用本机模拟 HTTP 服务跑通 `DubbingPipeline.run_text` 完整链路。

## 2026-12-31 全面检查与优化（配音、硬字幕、下载、字幕渲染）

- 提交：`96c83b4`。
- 配音 / TTS：
  - `app\core\dubbing\audio.py`：所有 FFmpeg 子进程加 Windows `CREATE_NO_WINDOW`；WAV 时长直接读文件头；时间轴输出按后缀选择 libmp3lame / flac / aac / libvorbis / libopus 编码，不再把非 MP3 都写成 AAC。
  - `app\core\dubbing\pipeline.py`：缓存校验与时长探测合并；合成重试复用已有时长；OpenAI 兼容接口的 `response_format` 与输出扩展名对齐（支持 mp3/opus/aac/flac/wav）；缓存哈希加入 IndexTTS 目录；并行合成某句失败时取消未开始任务并等已开始任务收尾，避免临时目录竞争。
  - `app\core\tts\index_tts.py`：切换模型版本/目录/设备时释放空闲旧桥接进程；关闭时注销 atexit。`openai_tts.py`：HTTP 200 返回 HTML/JSON/XML 等非音频内容时明确报错，不再写成伪音频文件；重试失败保留首次错误信息。`qwen3_tts.py` / `paddle_bridge.py`：关闭流句柄并注销 atexit。
  - 配音页：多说话人 IndexTTS 参考音频不再写入持久配置，启动时默认清空，并清理旧配置中残留的克隆字段；空参考音频填写参考原文时明确报错并清掉旧默认克隆音频；拖放音频只对 IndexTTS / SiliconFlow 生效；配置文本框绑定抽公共 helper；说话人解析结果按字幕路径/mtime/size 缓存；模型下拉索引越界保护；试听失败清理临时目录。
  - `app\core\dubbing\subtitle_parser.py`：`12:30 出发` 这类时间/纯数字冒号内容不再误判为说话人；`rewriter.py` 关闭 OpenAI 客户端；`voice_presets.py` 限制预设名称长度。
- 硬字幕 / 批量：
  - `BatchTask` 增加 `cancel_requested`；`stop_task(file_path)` 只从队列移除目标任务并标记取消，不再误清空其他等待任务；`stop_all` 标记所有当前任务取消；异步回调在任务取消后不再继续派发下一阶段。
  - 批量硬字幕取消会立即停止识别，跳过待处理 OCR 批次，且队列中后续没有硬字幕任务时及时释放 OCR 引擎。
- 下载引擎：
  - B 站 API 回退取消时不再被当成 CDN 失败继续重试下一线路，取消状态会传回 `MediaDownloader`；Windows 保留文件名修复（`CON.mp4` → `CON_.mp4`）；下载完成但找不到视频文件时明确报错。
- 更早 2.0 回迁批次：
  - `font_utils.py` 常见中文字体别名优先匹配，避免首次扫描全部系统字体；TTFont 句柄关闭。
  - `translate.py` / `optimize.py` 避免重复累加“翻译失败/优化失败”前缀，停止时关闭 OpenAI 客户端 / requests Session 并注销 atexit。
  - `style_manager.py` / `subtitle_style_interface.py` 校验样式名，拒绝路径分隔符、`..`、非法字符和尾部点/空格。
  - `ass_renderer.py` 默认背景尺寸不匹配时重画，预览缓存加入背景文件 mtime/size，FFmpeg 预览失败不再返回不存在的路径；`rounded_renderer.py` 输出 WebM 时改用 libvpx-vp9；`log_window.py` 兼容日志轮转/截断并关闭句柄；`video_utils.py` 修复异常路径 `process` 未初始化。
- 测试与验证：新增时间冒号说话人、预设名长度、硬字幕取消跳过 OCR 批次、B 站取消不重试、批量取消只移除目标任务、SiliconFlow 空参考清理、默认背景尺寸重画、样式名校验等回归测试；全量 225 项测试通过；配音页离屏启动冒烟通过；已同步安装版。

## 2026-12-31 圆角字幕合成去掉全帧 PNG 落盘

- 提交：`26b8d01`。
- `app\core\subtitle\rounded_renderer.py`：圆角字幕合成改为两遍内存渲染。第一遍只渲染到内存取包围盒，确定所有字幕共用的垂直带（进度 0～15%），不写全帧 PNG；第二遍按该带直接裁剪并保存 `sub_*.png`（进度 15～30%），不再产生 `full_*.png` 全帧落盘、回读和二次编码。空白帧、重叠字幕合成帧、ffconcat 时间轴、overlay 位置和 FFmpeg 编码参数保持不变。
- 测试与验证：`tests\test_rounded_renderer.py` 增加保存文件名监控，断言全程未保存 `full_*` 文件且 `sub_*.png` 尺寸仍为 1280×60；80 条 1280×720 字幕图片准备阶段实测约 1.35 秒降至 0.61 秒；全量 225 项测试通过；已同步安装版。

## 2027-01-01 维护与测试规范化

- 新增 `scripts\test.ps1`：统一单元测试入口，默认优先使用 `C:\Tools\VideoCaptioner\runtime\python.exe`，支持 `-Python`、`VIDEO_CAPTIONER_PYTHON`、仓库 `.venv`/`venv` 和 PATH 回退；设置 `PYTHONDONTWRITEBYTECODE=1`，执行 `unittest discover -s tests -p "test_*.py"`。
- 新增 `MAINTAINING.md`：整理仓库/运行环境、测试命令、日常提交流程、安装版同步、上游回迁边界和提交前检查清单；详细上游记录仍保留在本文件。
- 新增 `.github\workflows\tests.yml`：在推送或 PR 到 `local-bridge` 时用 Python 3.13 安装依赖并执行全量单元测试；继承自上游的 Docker 工作流（`docker-image.yml`、`docker-publish.yml`）已移除（当前 Docker 流程不可用且每日定时任务会无意义运行）。
- 完善 `.gitignore`（递归 `__pycache__/`、`.venv/`、`venv/`、测试/缓存目录等），并在 `README.md` 增加单元测试运行方式和维护文档入口。
- 测试与验证：`scripts\test.ps1` 默认和显式 `-Python` 两种方式均通过，全量 16 个测试文件、225 项测试通过。
- CI 首轮 Linux 验证补充：`requirements.txt` 显式补充 `httpx>=0.27.0`（代码有直接导入，不再依赖 `openai` 传递）；`tests\test_voice_design.py` 按平台构造 `.venv` 解释器路径，`tests\test_subtitle_style.py` 用临时目录验证 `微软雅黑` 字体别名解析，`tests\test_backport_companions.py` 模拟 `os.startfile` 以在非 Windows 环境验证 `explorer /select,` 参数，不再依赖 Windows 已安装字体或系统接口。
- 清理历史命名：将 `app\core\utils\test_opanai.py` 重命名为 `app\core\utils\openai_utils.py`（函数名保持不变），同步更新 `app\thread\subtitle_thread.py`、`app\view\setting_interface.py`、`tests\test_ported_small_features.py` 的导入与 patch 路径；全量 225 项测试通过，并同步安装版（清理旧 `test_opanai.py`）后验证运行时导入。
- 将长期开发分支 `local-asr-bridge` 重命名为 `local-bridge`：同步更新 GitHub 默认分支、本地跟踪、CI 触发分支、README 和文档引用，并删除旧远端分支。

