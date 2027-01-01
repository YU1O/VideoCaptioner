# 维护与测试说明

本文件是 VideoCaptioner 个人 fork 的日常维护入口。详细的上游逐提交筛选、回迁记录和同步游标仍在 [docs/fork-upstream.md](docs/fork-upstream.md)。

## 仓库与运行环境

- 开发仓库：`C:\Projects\VideoCaptioner`
- 安装运行目录：`C:\Tools\VideoCaptioner`
- 安装版 Python 运行时：`C:\Tools\VideoCaptioner\runtime\python.exe`（Python 3.13，已装齐项目依赖）
- 工作分支：`local-asr-bridge`
- 远程仓库：
  - `origin`：`https://github.com/YU1O/VideoCaptioner.git`（日常推送目标）
  - `upstream`：`https://github.com/WEIFENG2333/VideoCaptioner.git`（只读参考，推送地址为 `no_push`）
- 当前 fork 不单独发布安装包，`app/config.py` 的 `VERSION` 保留上游基线 `v1.3.3`；上游标签不要移动或删除。

## 单元测试

在仓库根目录运行：

```powershell
.\scripts\test.ps1
```

需要查看每个测试名时：

```powershell
.\scripts\test.ps1 -VerboseOutput
```

脚本按以下顺序查找 Python：

1. `-Python <路径或命令>` 参数
2. 环境变量 `VIDEO_CAPTIONER_PYTHON`
3. `C:\Tools\VideoCaptioner\runtime\python.exe`
4. 仓库内 `.venv\Scripts\python.exe`、`venv\Scripts\python.exe`
5. PATH 中的 `python`

脚本会设置 `PYTHONDONTWRITEBYTECODE=1`，并从仓库根目录执行：

```powershell
python -m unittest discover -s tests -p "test_*.py"
```

- 测试只收集 `tests/` 下的 `test_*.py`，不会误收 `app/core/utils/test_opanai.py` 这类手动 API 测试函数。
- 当前基线：16 个测试文件、225 项测试通过（2027-01-01，Windows 安装版运行时，约 6.6 秒）。
- 测试使用标准库 `unittest` 和 mock，不调用真实模型与外部 API；涉及字幕合成的用例需要 `ffmpeg`。
- 新建环境时先安装 Python 3.13 依赖（`pip install -r requirements.txt`），并确保 `ffmpeg` 可用。
- `.github/workflows/tests.yml` 会在推送到 `local-asr-bridge` 或向其发 PR 时执行同一套测试；`docker-*.yml` 是继承自上游的 Docker 流程，仍只监听 `master`，与日常开发分支无关。

## 日常修改流程

1. 开始前确认工作区干净：`git status --short`。
2. 修改代码或文档；不要创建 backup 备份目录/文件，git 本身就是历史记录。
3. 运行 `.\scripts\test.ps1`，确认全量测试通过。
4. 检查 `git diff` 后提交，提交信息沿用现有风格（`feat:` / `fix:` / `docs:` / `perf:` / `tweak:` + 中文摘要）。
5. 推送到 `origin` 当前分支：`git push origin local-asr-bridge`。

## 同步到安装版

同步前先关闭安装版 VideoCaptioner：

```powershell
.\scripts\sync-to-installed.ps1 -DryRun
.\scripts\sync-to-installed.ps1
```

- 需要清理目标目录中已不存在的旧文件时加 `-Clean`，先用 `-DryRun` 确认影响范围。
- 同步范围：`app\`、`prep\`、`main.py`、`cli.py`、`resource\subtitle_style\`、`resource\fonts\`。
- 不自动覆盖：`prep\models\`、`AppData\`（含用户配置和模型）、`runtime\`、`voice_presets\`、`resource\translations`、`resource\bin`。
- `scripts\` 和 `docs\` 属于开发工具和文档，不同步到安装目录。

## 上游同步

- 不直接 `merge` / `rebase` 整个上游分支：本地 fork 仍基于旧 `app/` 结构，上游 `v2.0.0` 已重写目录，并且本地与上游没有共同 merge-base。
- 开始前查看 [docs/fork-upstream.md](docs/fork-upstream.md) 的「上游同步游标」，只筛选游标之后的新提交：
  - `git -C C:\Projects\VideoCaptioner -c http.proxy=http://127.0.0.1:7897 fetch upstream --tags`
  - `git -C C:\Projects\VideoCaptioner log --no-merges --reverse --oneline <上次游标>..upstream/master`
- 按 `bugfix > 小功能 > 重构` 取舍；涉及 `videocaptioner/` 新结构或新版 UI 的提交先对照本地 `app/` 结构手工拆分，不整体照搬。
- 完成一批回迁后：跑全量测试 → 把新提交、取舍结论和验证结果补到 `docs/fork-upstream.md` → 更新「上游同步游标」表格。

## 本地定制边界

回迁上游或重构时优先保持以下本地功能不被覆盖：

- 本地 ASR 桥接：Qwen3-ASR / MOSS-Transcribe-Diarize、音频预处理、本地路径解析
- 硬字幕 OCR：Paddle-OCR PP-OCRv6 / PP-OCRv5 桥接、批量与并发 OCR
- 配音与 TTS：Edge、本地 IndexTTS 2.0/2.5、SiliconFlow、Gemini、OpenAI 兼容接口，多说话人、文本朗读、音色预设/音色设计
- 下载引擎：站点分流代理、浏览器登录态回退、B 站 API 回退
- 字幕样式与渲染：单遍圆角字幕合成、ASS 预检与进度处理
- 个人界面调整：设置页精简、移除启动版本检查/公告弹窗等

## 提交前检查清单

- [ ] `.\scripts\test.ps1` 全部通过
- [ ] `git status --short` 中没有临时文件或无关改动
- [ ] 涉及用户可见行为/维护流程时同步更新 README 或本文件
- [ ] 涉及上游回迁时更新 `docs/fork-upstream.md` 的提交记录与同步游标
- [ ] 需要安装版验证时先 `-DryRun`，再执行同步并做运行时冒烟验证
- [ ] 只推送 `origin`，不向 `upstream` 写入
