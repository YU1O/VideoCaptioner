# 本地 Fork 维护与上游回迁说明

这个仓库是 `WEIFENG2333/VideoCaptioner` 的个人定制版本，基于上游 `v1.3.3` 改造，长期分支为 `local-asr-bridge`。

本地版本主要增加了 Qwen3-ASR / MOSS-Transcribe-Diarize 的本地桥接和音频预处理支持，同时保留了一些从上游主分支回迁的修复和功能。后续跟上游更新时按“按需挑选、逐个验证”的方式处理，不直接 merge/rebase 整个上游分支。

## 仓库与目录约定

- 开发仓库：`C:\Projects\VideoCaptioner`
- 安装运行目录：`C:\Tools\VideoCaptioner`
- 远程仓库：
  - `origin`：`https://github.com/YU1O/VideoCaptioner.git`
  - `upstream`：`https://github.com/WEIFENG2333/VideoCaptioner.git`（推送地址已设为 `no_push`）
- 主分支：`local-asr-bridge`
- 本地基线标签：`local-2026-12-28`（`dc7b46c`）
- 上游对照标签：`v1.3.3`（本地版本来源）、`v1.4.2`（已检查的上游最新版本）

仓库内容与安装目录的对应关系：

| 仓库内容 | 安装目录 | 说明 |
| --- | --- | --- |
| `app\` | `C:\Tools\VideoCaptioner\app\` | 应用源码 |
| `prep\` | `C:\Tools\VideoCaptioner\prep\` | 音频预处理脚本与过滤器；`prep\models\` 是运行时模型目录，同步时保护不覆盖、不清理 |
| `main.py` | `C:\Tools\VideoCaptioner\_pystand_static.int` | 程序入口 |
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

## 路径配置

路径解析集中在 `app\common\local_paths.py`，支持环境变量覆盖：

| 环境变量 | 作用 | 默认值 |
| --- | --- | --- |
| `VIDEO_CAPTIONER_LOCAL_AI_ROOT` | 本地 AI 项目根目录 | `C:\AI` |
| `QWEN3_ASR_HOME` | Qwen3-Audio/ASR 项目目录 | `<AI_ROOT>\Qwen3-Audio\ASR` |
| `MOSS_ASR_HOME` | MOSS-Transcribe-Diarize 项目目录 | `<AI_ROOT>\MOSS-Transcribe-Diarize` |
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

- 同步 `app\`、`prep\`（保护 `prep\models\`）和 `main.py` → `_pystand_static.int`
- 忽略 `__pycache__` / `.pyc`，复制 `.py` 后清理对应旧缓存
- 文本文件仅换行符（LF/CRLF）不同时视为未变化，不重复覆盖
- 不会改动 `runtime\`、`resource\`、`AppData\` 和模型

## 选择性回迁上游的工作流

### 1. 确认工作区干净并更新上游引用

```powershell
$repo = 'C:\Projects\VideoCaptioner'
git -C $repo status --short --branch
git -C $repo -c http.proxy=http://127.0.0.1:7897 fetch upstream --tags
```

### 2. 查看候选改动

```powershell
# 上次对照版本到新版本之间的提交
git -C $repo log --oneline --decorate v1.3.3..upstream/v1.4.2

# 只看某个路径的改动
git -C $repo log --stat v1.3.3..upstream/v1.4.2 -- app/core/subtitle_processor

# 查看某个提交的具体修改
git -C $repo show <commit> --stat
git -C $repo show <commit> -- <path>
```

### 3. 选择性移植

- 上游提交改动范围小、目标文件在本地未大改时，优先用 `git cherry-pick -x <commit>`。
- 上游 `v1.4.x` 做了目录重构（`app\` 迁到 `videocaptioner\ui\` 和 `videocaptioner\core\`），不能直接整体 merge/rebase。遇到路径迁移的提交，用 `git show upstream/v1.4.2:<new_path>` 对照新文件，把需要的 hunks 手动移植到当前 `app\` 结构。
- 涉及本地 ASR 桥接改动过的文件时，先对照 `git diff v1.3.3..HEAD -- <file>`，避免覆盖本地定制。
- 建议每次回迁在临时分支进行并验证后再合回 `local-asr-bridge`：

```powershell
git -C $repo switch -c port/<topic>
# cherry-pick 或手动修改并提交
git -C $repo switch local-asr-bridge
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
git -C C:\Projects\VideoCaptioner push origin local-asr-bridge
```

回迁完成后可再打一个本地基线标签（例如 `local-YYYY-MM-DD`）并推送，方便以后对比上游。
