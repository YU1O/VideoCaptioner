# 本地命令行（薄适配层）

本地旧架构上的 CLI 直接复用现有 `TaskFactory` 和任务线程，不依赖 2.0 的 `videocaptioner.core`。未显式传入的选项默认沿用本地应用设置（`AppData\settings.json`）。

## 运行方式

安装目录：

```powershell
cd C:\Tools\VideoCaptioner
.\runtime\python.exe cli.py --help
```

源码环境：

```powershell
python cli.py --help
```

也可以从项目根目录运行 `python -m app.cli --help`。

## 命令

### `transcribe` — 语音转字幕

```powershell
cli.py transcribe video.mp4 --format srt -o out.srt
```

| 选项 | 说明 |
| --- | --- |
| `--asr` | `bijian` / `jianying` / `faster-whisper` / `whisper-cpp` / `whisper-api` / `qwen3` / `moss` |
| `--language` | 源语言，如 `zh`、`en`、`ja` 或 `auto` |
| `--format` | 输出格式：`srt` / `ass` / `vtt` / `txt` / `all` |
| `--word-timestamps` | 输出词级时间戳 |
| `--device` | 本地 ASR 设备：`auto` / `cuda` / `cpu`（faster-whisper / qwen3 / moss） |
| `-o, --output` | 输出文件或目录；指定 `.srt` / `.ass` / `.vtt` / `.txt` 扩展名且未传 `--format` 时会自动匹配格式 |

### `subtitle` — 字幕断句 / 优化 / 翻译

```powershell
cli.py subtitle input.srt --translator bing --target-language en -o out.srt
```

| 选项 | 说明 |
| --- | --- |
| `--translator` | `llm` / `deeplx` / `bing` / `google`；指定后自动开启翻译 |
| `--target-language` | `zh-Hans`、`zh-Hant`、`en`、`ja`、`ko` 等或中文语言名；指定后自动开启翻译 |
| `--translate` / `--no-translate` | 显式开启或关闭翻译（默认沿用应用设置） |
| `--optimize` / `--no-optimize` | 显式开启或关闭字幕优化 |
| `--split` / `--no-split` | 显式开启或关闭字幕断句 |
| `--reflect` | 反思式翻译（仅 LLM 翻译） |
| `--layout` | 双语布局：`target-above` / `source-above` / `target-only` / `source-only` |
| `--prompt` | 自定义提示词 |
| `--api-key` / `--api-base` / `--model` | 覆盖应用设置中的 LLM 配置 |
| `-o, --output` | 输出字幕文件或目录 |

### `synthesize` — 字幕合成到视频

```powershell
cli.py synthesize video.mp4 -s sub.srt --subtitle-mode hard --render-mode rounded -o out.mp4
```

| 选项 | 说明 |
| --- | --- |
| `-s, --subtitle` | 字幕文件（必填） |
| `--subtitle-mode` | `soft` 软字幕 / `hard` 烧录 |
| `--quality` | `ultra` / `high` / `medium` / `low` |
| `--style` / `--no-style` | 指定样式预设 / 关闭样式字幕 |
| `--render-mode` | `ass`（描边样式）/ `rounded`（圆角背景） |
| `--layout` | 双语布局 |
| `-o, --output` | 输出视频文件或目录 |

### `process` — 全流程：转录 → 字幕处理 → 合成

```powershell
cli.py process video.mp4 --translator bing --target-language zh-Hans
```

支持上面转录、字幕、合成三组选项，额外提供：

| 选项 | 说明 |
| --- | --- |
| `--no-synthesize` | 只输出字幕，跳过视频合成 |
| `--work-dir` | 中间文件目录（默认沿用应用设置的工作目录） |
| `-o, --output` | 最终视频或字幕文件/目录 |

输入是音频文件（mp3/wav/m4a/flac 等）时会自动跳过视频合成。

### `dub` — 根据字幕生成配音音轨

```powershell
# Edge 免费音色，生成音轨并合入视频
cli.py dub sub.srt --video video.mp4 --provider edge --voice zh-CN-XiaoxiaoNeural

# 本地 IndexTTS 克隆音色
cli.py dub sub.srt --video video.mp4 --provider index-tts --ref-audio voice.wav

# SiliconFlow 预设音色 / 参考音频克隆
cli.py dub sub.srt --provider siliconflow --api-key KEY --voice anna
cli.py dub sub.srt --provider siliconflow --api-key KEY --ref-audio ref.wav --clone-text "参考音频原文"

# Gemini TTS
cli.py dub sub.srt --provider gemini --api-key KEY --voice Kore --style-prompt "自然清晰地朗读"

# 多说话人 + 原声闪避
cli.py dub sub.srt --video video.mp4 --provider index-tts --ref-audio default.wav `
  --speaker-voice "Alice=alice.wav" --speaker-voice "Bob=bob.wav"
cli.py dub sub.srt --video video.mp4 --provider siliconflow --api-key KEY `
  --speaker-voice "Alice=bella" --speaker-clone "Bob=ref.wav|我是 Bob" --audio-mode duck
```

| 选项 | 说明 |
| --- | --- |
| `subtitle` | 字幕文件（SRT / ASS / VTT / JSON，必填） |
| `--video` | 可选；提供后同时生成 `.dubbed.mp4` |
| `--provider` | `edge`（免费在线）/ `index-tts`（本地克隆）/ `siliconflow`（CosyVoice2，支持克隆）/ `gemini`（不支持克隆） |
| `--voice` | Edge / Gemini / SiliconFlow 音色；本地 IndexTTS 也可填参考音频路径 |
| `--ref-audio` | 参考音频：IndexTTS 克隆必填；SiliconFlow 克隆可选（需配合 `--clone-text`） |
| `--clone-text` | SiliconFlow 参考音频对应的原文（克隆时必填） |
| `--api-key` / `--api-base` / `--model` | 云端提供商的 API Key、接口地址和模型（也可用环境变量 `SILICONFLOW_API_KEY` / `GEMINI_API_KEY`） |
| `--index-tts-dir` | Index-TTS 项目目录（默认 `C:\AI\Index-TTS`） |
| `--index-tts-version` | `2.5`（默认）或 `2` |
| `--lang` | IndexTTS 朗读语言：`auto` / `zh` / `en` / `ja` / `es` / `ar`（仅 2.5 生效；2.0 只支持中文和英文，不需要指定） |
| `--text-track` | `auto`（优先译文）/ `source` / `target` |
| `--timing` | `balanced`（默认，短句保持自然语速，超时小幅加速）/ `none` |
| `--max-speed` | 超时贴合的最大加速倍率，默认 `1.4`；仍超出时会合并重复句或在下一句前淡出截断并提示，避免叠音 |
| `--speed` / `--gain` | 全局语速倍率 `0.5`～`2.0`（默认 `1.0`）与音量增益 `-10`～`10` dB（默认 `0`） |
| `--style-prompt` | 风格提示（SiliconFlow / Gemini 生效） |
| `--speaker-voice NAME=VOICE` | 按说话人指定音色；可重复。IndexTTS 可填该角色的参考音频路径 |
| `--speaker-style NAME=PROMPT` | 按说话人指定风格提示；可重复（SiliconFlow / Gemini 生效） |
| `--speaker-clone NAME=AUDIO\|TEXT` | 按说话人指定克隆参考音频与原文；可重复（SiliconFlow 克隆必填原文） |
| `--mix-original` / `--no-mix-original` | 混入原声 / 替换原声 |
| `--audio-mode` | `replace` / `mix` / `duck`；`duck` 在配音出现时自动压低原声 |
| `--original-volume` | 混音时原声音量（`0`～`1`） |
| `--rewrite` / `--no-rewrite` | 是否用当前 LLM 压缩过长台词（只改配音，不改字幕） |
| `--audio-output` | 配音音轨输出路径（默认 `.dubbed.wav`） |
| `--no-cache` | 不使用分段配音缓存 |
| `-o, --output` | 输出视频（有 `--video` 时）或音轨文件/目录 |
| `--quiet` | 不显示进度 |

字幕中的 `[说话人]`、`说话人:`、`【说话人】` 标签会自动识别；未单独配置的角色沿用默认音色/参考音频。没有标签的普通字幕会全部使用默认音色。

### `download` — 从 URL 下载视频与字幕

```powershell
cli.py download <url> -o downloads
```

| 选项 | 说明 |
| --- | --- |
| `-o, --output` | 下载目录（默认沿用应用设置的工作目录） |
| `--no-subtitle` | 不下载字幕 |
| `--thumbnail` | 下载缩略图 |

### `extract-hardsub` — 提取视频硬字幕

```powershell
cli.py extract-hardsub video.mp4 -o out.srt
```

使用本地 `Paddle-OCR` 项目的 `bridge.py`（默认 `C:\AI\Paddle-OCR`，可在硬字幕提取页右上角选择目录，或通过 `PADDLE_OCR_HOME` / `--paddle-ocr-dir` 覆盖），不会复制模型。默认自动检测字幕区域，输出 `{视频名}.hardsub.srt`。GUI 默认识别语言为 PP-OCRv6（中/英/日文）；韩文首次选择会自动下载 PP-OCRv5 模型。

| 选项 | 说明 |
| --- | --- |
| `--mode` | 抽帧密度：`fast`（0.5s）/ `standard`（0.3s）/ `accurate`（0.2s） |
| `--interval` | 自定义抽帧间隔（秒），覆盖 `--mode` 预设 |
| `--roi` | 手动字幕区域 `x,y,w,h`（原始分辨率像素）；指定后所见即所得，不再做居中/字号过滤 |
| `--no-auto-region` | 跳过自动区域检测，直接使用底部默认字幕区域 |
| `--ocr-device` / `--device` | Paddle-OCR 设备：`gpu:0`（默认）/ `cpu`（`cuda`、`auto` 也映射为 `gpu:0`） |
| `--ocr-lang` | OCR 语言：`ch`（默认，PP-OCRv6，中/英/日文，含繁体中文）/ `korean`（PP-OCRv5，韩文） |
| `--ocr-workers` | OCR 并发进程数：`1`（省显存）或 `2`（默认，约 1.5 倍识别速度，多占约 1GB 显存） |
| `--paddle-ocr-dir` | Paddle-OCR 项目目录（含 `bridge.py` 与 `.venv`） |
| `-o, --output` | 输出字幕文件（默认视频旁 `{stem}.hardsub.srt`） |

运行依赖：VideoCaptioner 的 Python 运行时需要 `numpy`（`runtime\python.exe -m pip install numpy`）；OCR 推理在 Paddle-OCR 自己的 `.venv` 中完成。

## 路径与退出码

- `-o` 指向已存在目录、以路径分隔符结尾或不带扩展名时按目录处理；否则按文件处理。
- 成功返回 `0`；参数或任务失败返回 `1`；Ctrl+C 返回 `130`。
- 设置 `VIDEOCAPTIONER_CLI_DEBUG=1` 可在未预期异常时输出完整 Python 堆栈。
