"""配音页：按现有界面风格选择字幕、提供商/音色、试听并生成配音。"""

from __future__ import annotations

import shutil
from pathlib import Path

from PyQt5.QtCore import Qt, QUrl
from PyQt5.QtMultimedia import QMediaContent, QMediaPlayer
from PyQt5.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SubtitleLabel,
)

from app.common.config import cfg
from app.common.local_paths import resolve_index_tts_home
from app.core.dubbing import DubbingTask, build_dubbing_config
from app.core.entities import SupportedSubtitleFormats, SupportedVideoFormats
from app.core.tts import (
    EDGE_VOICES,
    SpeechProviderConfig,
    index_tts_ready,
)
from app.core.utils.platform_utils import open_folder
from app.thread.dubbing_thread import DubbingThread, TTSVoicePreviewThread

_AUDIO_FILTER = "音频文件 (*.wav *.mp3 *.flac *.m4a *.ogg *.opus)"
_SUBTITLE_EXTS = {f".{fmt.value}" for fmt in SupportedSubtitleFormats} | {".json"}
_VIDEO_EXTS = {f".{fmt.value}" for fmt in SupportedVideoFormats}
_AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".opus"}
_LANG_VALUES = ["auto", "ZH", "EN", "JA", "ES", "AR"]
_LANG_LABELS = ["自动判断", "中文", "English", "日本語", "西班牙语", "阿拉伯语"]
_MODEL_VALUES = ["2.5", "2"]
_MODEL_LABELS = ["IndexTTS 2.5", "IndexTTS 2.0"]


def _dropped_local_files(event) -> list[Path]:
    """返回拖放事件中的本地文件，忽略目录和无效路径。"""
    if not event.mimeData().hasUrls():
        return []
    files: list[Path] = []
    for url in event.mimeData().urls():
        path = url.toLocalFile()
        if path:
            file_path = Path(path)
            if file_path.is_file():
                files.append(file_path)
    return files


class _FileDropLineEdit(LineEdit):
    """只接受指定扩展名本地文件的输入框。"""

    def __init__(self, parent=None, suffixes=None, on_drop=None):
        super().__init__(parent)
        self._drop_suffixes = set(suffixes or ())
        self._on_drop = on_drop
        self.setAcceptDrops(True)

    def _matching_file(self, event) -> str | None:
        for file_path in _dropped_local_files(event):
            if file_path.suffix.lower() in self._drop_suffixes:
                return str(file_path)
        return None

    def dragEnterEvent(self, event) -> None:
        if self._matching_file(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        path = self._matching_file(event)
        if not path:
            event.ignore()
            return
        self.setText(path)
        if self._on_drop is not None:
            self._on_drop()
        event.acceptProposedAction()


class DubbingInterface(QWidget):
    """配音工作台。"""

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("dubbingInterface")
        self.setWindowTitle(self.tr("配音"))
        self.setAcceptDrops(True)

        self._dubbing_thread: DubbingThread | None = None
        self._preview_thread: TTSVoicePreviewThread | None = None
        self._last_output_dir: str | None = None
        self._last_preview_path: str | None = None
        self._player = QMediaPlayer(self)

        self._build_ui()
        self._load_values()
        self._bind_signals()
        self._apply_provider_visibility()
        self._apply_model_visibility()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.scrollArea = QScrollArea(self)
        self.scrollArea.setWidgetResizable(True)
        self.scrollArea.setFrameShape(QFrame.NoFrame)
        self.scrollArea.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scrollArea.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        self.scrollWidget = QWidget()
        self.scrollWidget.setObjectName("dubbingScrollWidget")
        self.scrollWidget.setStyleSheet(
            "#dubbingScrollWidget { background: transparent; }"
        )
        self.scrollArea.setWidget(self.scrollWidget)
        outer.addWidget(self.scrollArea, 1)

        root = QVBoxLayout(self.scrollWidget)
        root.setContentsMargins(24, 18, 24, 16)
        root.setSpacing(12)

        self.titleLabel = SubtitleLabel("配音", self)
        self.subtitleLabel = CaptionLabel(
            "根据字幕生成配音音轨，可选合入视频",
            self,
        )
        self.subtitleLabel.setWordWrap(True)
        root.addWidget(self.titleLabel)
        root.addWidget(self.subtitleLabel)

        root.addWidget(self._build_files_card())
        root.addWidget(self._build_voice_card())
        root.addWidget(self._build_options_card())
        root.addStretch(1)

        bottom = QWidget(self)
        bottom_layout = QHBoxLayout(bottom)
        bottom_layout.setContentsMargins(24, 8, 24, 12)
        bottom_layout.setSpacing(10)
        self.progressBar = ProgressBar(bottom)
        self.progressBar.setValue(0)
        self.progressBar.setMinimumWidth(150)
        self.statusLabel = BodyLabel("就绪", bottom)
        self.statusLabel.setMinimumWidth(110)
        bottom_layout.addWidget(self.progressBar, 1)
        bottom_layout.addWidget(self.statusLabel)
        self.openBtn = PushButton(FIF.FOLDER, "打开输出目录", bottom)
        bottom_layout.addWidget(self.openBtn)
        self.startBtn = PrimaryPushButton(FIF.PLAY, "开始配音", bottom)
        self.startBtn.setFixedHeight(34)
        bottom_layout.addWidget(self.startBtn)
        outer.addWidget(bottom)

    def _build_files_card(self) -> CardWidget:
        card = CardWidget(self)
        layout = QGridLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setHorizontalSpacing(12)
        layout.setVerticalSpacing(10)
        layout.setColumnStretch(1, 1)

        layout.addWidget(BodyLabel("字幕文件", card), 0, 0)
        self.subtitleEdit = _FileDropLineEdit(card, _SUBTITLE_EXTS)
        self.subtitleEdit.setPlaceholderText("选择或拖入字幕文件（SRT / ASS / VTT / JSON）")
        layout.addWidget(self.subtitleEdit, 0, 1)
        self.subtitleBtn = PushButton(FIF.FOLDER, "选择字幕", card)
        layout.addWidget(self.subtitleBtn, 0, 2)

        layout.addWidget(BodyLabel("视频文件（可选）", card), 1, 0)
        self.videoEdit = _FileDropLineEdit(card, _VIDEO_EXTS)
        self.videoEdit.setPlaceholderText("可拖入视频；不选则只生成配音音轨，选择后另生成配音视频")
        layout.addWidget(self.videoEdit, 1, 1)
        self.videoBtn = PushButton(FIF.VIDEO, "选择视频", card)
        layout.addWidget(self.videoBtn, 1, 2)

        hint = CaptionLabel(
            "输出到源文件旁：音轨为 {原名}.dubbed.wav，视频为 {原名}.dubbed.mp4",
            card,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint, 2, 0, 1, 3)
        return card

    def _build_voice_card(self) -> CardWidget:
        card = CardWidget(self)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        provider_row = QHBoxLayout()
        provider_row.setSpacing(12)
        provider_row.addWidget(BodyLabel("配音提供商", card))
        self.providerCombo = ComboBox(card)
        self.providerCombo.addItems(["Edge 免费配音", "IndexTTS"])
        self.providerCombo.setMinimumWidth(220)
        provider_row.addWidget(self.providerCombo)
        self.providerHint = CaptionLabel(card)
        provider_row.addWidget(self.providerHint, 1)
        layout.addLayout(provider_row)

        # Edge 音色
        self.edgePanel = QWidget(card)
        edge_layout = QGridLayout(self.edgePanel)
        edge_layout.setContentsMargins(0, 0, 0, 0)
        edge_layout.setHorizontalSpacing(12)
        edge_layout.setVerticalSpacing(8)
        edge_layout.setColumnStretch(1, 1)
        edge_layout.addWidget(BodyLabel("音色", self.edgePanel), 0, 0)
        self.edgeVoiceCombo = ComboBox(self.edgePanel)
        for label, voice_id in EDGE_VOICES:
            self.edgeVoiceCombo.addItem(label)
        edge_layout.addWidget(self.edgeVoiceCombo, 0, 1)
        layout.addWidget(self.edgePanel)

        # IndexTTS
        self.indexPanel = QWidget(card)
        index_layout = QGridLayout(self.indexPanel)
        index_layout.setContentsMargins(0, 0, 0, 0)
        index_layout.setHorizontalSpacing(12)
        index_layout.setVerticalSpacing(8)
        index_layout.setColumnStretch(1, 1)

        index_layout.addWidget(BodyLabel("参考音频", self.indexPanel), 0, 0)
        self.refAudioEdit = _FileDropLineEdit(
            self.indexPanel, _AUDIO_EXTS, self._on_ref_audio_edited
        )
        self.refAudioEdit.setPlaceholderText("选择或拖入 5～15 秒清晰人声参考音频，用于克隆音色")
        index_layout.addWidget(self.refAudioEdit, 0, 1)
        self.refAudioBtn = PushButton(FIF.FOLDER, "选择音频", self.indexPanel)
        index_layout.addWidget(self.refAudioBtn, 0, 2)

        index_layout.addWidget(BodyLabel("IndexTTS 目录", self.indexPanel), 1, 0)
        self.indexDirEdit = LineEdit(self.indexPanel)
        self.indexDirEdit.setReadOnly(True)
        self.indexDirEdit.setPlaceholderText("Index-TTS 项目目录")
        index_layout.addWidget(self.indexDirEdit, 1, 1)
        self.indexDirBtn = PushButton(FIF.FOLDER, "选择目录", self.indexPanel)
        index_layout.addWidget(self.indexDirBtn, 1, 2)

        lang_row = QHBoxLayout()
        lang_row.setSpacing(10)
        self.langLabel = BodyLabel("朗读语言", self.indexPanel)
        lang_row.addWidget(self.langLabel)
        self.langCombo = ComboBox(self.indexPanel)
        self.langCombo.addItems(_LANG_LABELS)
        lang_row.addWidget(self.langCombo)
        lang_row.addSpacing(18)
        lang_row.addWidget(BodyLabel("模型版本", self.indexPanel))
        self.modelCombo = ComboBox(self.indexPanel)
        self.modelCombo.addItems(_MODEL_LABELS)
        lang_row.addWidget(self.modelCombo)
        lang_row.addStretch(1)
        index_layout.addLayout(lang_row, 2, 0, 1, 3)

        self.indexHint = CaptionLabel(
            "首次试听/配音会加载 IndexTTS 模型，需要等待几十秒；模型使用 Index-TTS 自己的虚拟环境，不会装入 VideoCaptioner 运行时。",
            self.indexPanel,
        )
        self.indexHint.setWordWrap(True)
        index_layout.addWidget(self.indexHint, 3, 0, 1, 3)
        layout.addWidget(self.indexPanel)

        # 试听
        preview_row = QHBoxLayout()
        preview_row.setSpacing(8)
        preview_row.addWidget(BodyLabel("试听文案", card))
        self.trialEdit = LineEdit(card)
        self.trialEdit.setText("你好，这是配音试听。")
        self.trialEdit.setPlaceholderText("输入一句试听文案")
        preview_row.addWidget(self.trialEdit, 1)
        self.previewBtn = PushButton(FIF.PLAY, "试听", card)
        preview_row.addWidget(self.previewBtn)
        layout.addLayout(preview_row)
        return card

    def _build_options_card(self) -> CardWidget:
        card = CardWidget(self)
        layout = QGridLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setHorizontalSpacing(18)
        layout.setVerticalSpacing(10)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 1)

        self.fitCheck = CheckBox("超时自动适度加速", card)
        self.fitCheck.setToolTip(
            "短句保持自然语速；仅在超过字幕时间时小幅加速（最高约 1.35 倍），超出过多则保持原速并提示"
        )
        layout.addWidget(self.fitCheck, 0, 0)

        self.rewriteCheck = CheckBox("用 LLM 压缩过长台词", card)
        self.rewriteCheck.setToolTip("只改写配音文本，不修改原字幕文件；使用当前配置的 LLM")
        layout.addWidget(self.rewriteCheck, 0, 1)

        self.mixCheck = CheckBox("混入原声（不替换原声）", card)
        self.mixCheck.setToolTip("勾选后保留视频原声并与配音混合；不勾选则完全替换原声")
        layout.addWidget(self.mixCheck, 1, 0)

        volume_row = QHBoxLayout()
        volume_row.setSpacing(8)
        volume_row.addWidget(BodyLabel("原声音量", card))
        self.volumeSpin = QSpinBox(card)
        self.volumeSpin.setRange(0, 100)
        self.volumeSpin.setSuffix("%")
        self.volumeSpin.setFixedWidth(96)
        volume_row.addWidget(self.volumeSpin)
        volume_row.addStretch(1)
        layout.addLayout(volume_row, 1, 1)
        return card

    # -------------------------------------------------------------- values
    def _load_values(self) -> None:
        provider = str(cfg.dubbing_provider.value or "edge")
        self.providerCombo.setCurrentIndex(1 if provider == "index_tts" else 0)
        self.providerHint.setText(
            "免 API Key，适合快速生成中文或英文配音"
            if provider != "index_tts"
            else "使用参考音频克隆音色，无需联网付费"
        )

        edge_voice = str(cfg.dubbing_edge_voice.value or EDGE_VOICES[0][1])
        voice_index = 0
        for index, (_, voice_id) in enumerate(EDGE_VOICES):
            if voice_id == edge_voice:
                voice_index = index
                break
        else:
            self.edgeVoiceCombo.addItem(f"自定义音色（{edge_voice}）")
            voice_index = self.edgeVoiceCombo.count() - 1
        self.edgeVoiceCombo.setCurrentIndex(voice_index)

        self.refAudioEdit.setText(str(cfg.dubbing_index_tts_ref_audio.value or ""))
        configured_dir = str(cfg.dubbing_index_tts_dir.value or "").strip()
        display_dir = configured_dir or str(resolve_index_tts_home())
        self.indexDirEdit.setText(display_dir)
        self.indexDirEdit.setToolTip(display_dir)

        lang = str(cfg.dubbing_index_tts_lang.value or "auto")
        self.langCombo.setCurrentIndex(
            _LANG_VALUES.index(lang) if lang in _LANG_VALUES else 0
        )
        model = str(cfg.dubbing_index_tts_model.value or "2.5")
        self.modelCombo.setCurrentIndex(
            _MODEL_VALUES.index(model) if model in _MODEL_VALUES else 0
        )

        self.fitCheck.setChecked(bool(cfg.dubbing_fit_timing.value))
        self.rewriteCheck.setChecked(bool(cfg.dubbing_rewrite_too_long.value))
        self.mixCheck.setChecked(bool(cfg.dubbing_mix_original.value))
        self.volumeSpin.setValue(int(cfg.dubbing_original_volume.value or 25))
        self._update_volume_state()

    def _bind_signals(self) -> None:
        self.subtitleBtn.clicked.connect(self._choose_subtitle)
        self.videoBtn.clicked.connect(self._choose_video)
        self.refAudioBtn.clicked.connect(self._choose_ref_audio)
        self.indexDirBtn.clicked.connect(self._choose_index_dir)
        self.previewBtn.clicked.connect(self._on_preview)
        self.startBtn.clicked.connect(self._on_start)
        self.openBtn.clicked.connect(self._open_output_dir)

        self.providerCombo.currentIndexChanged.connect(self._on_provider_changed)
        self.edgeVoiceCombo.currentIndexChanged.connect(self._on_edge_voice_changed)
        self.langCombo.currentIndexChanged.connect(self._on_index_lang_changed)
        self.modelCombo.currentIndexChanged.connect(self._on_index_model_changed)
        self.refAudioEdit.editingFinished.connect(self._on_ref_audio_edited)
        self.fitCheck.toggled.connect(
            lambda checked: cfg.set(cfg.dubbing_fit_timing, bool(checked))
        )
        self.rewriteCheck.toggled.connect(
            lambda checked: cfg.set(cfg.dubbing_rewrite_too_long, bool(checked))
        )
        self.mixCheck.toggled.connect(self._on_mix_changed)
        self.volumeSpin.valueChanged.connect(
            lambda value: cfg.set(cfg.dubbing_original_volume, int(value))
        )

    # ------------------------------------------------------------- actions
    def _provider(self) -> str:
        return "index_tts" if self.providerCombo.currentIndex() == 1 else "edge"

    def _apply_provider_visibility(self) -> None:
        is_index = self._provider() == "index_tts"
        self.edgePanel.setVisible(not is_index)
        self.indexPanel.setVisible(is_index)
        self.providerHint.setText(
            "免 API Key，适合快速生成中文或英文配音"
            if not is_index
            else "使用参考音频克隆音色，无需联网付费"
        )

    def _apply_model_visibility(self) -> None:
        """IndexTTS 2.5 可选 5 种语言；2.0 固定中英文，语言下拉显示但不可选。"""
        version = _MODEL_VALUES[max(0, self.modelCombo.currentIndex())]
        is_v25 = version == "2.5"
        self.langLabel.setVisible(True)
        self.langCombo.blockSignals(True)
        self.langCombo.clear()
        if is_v25:
            self.langCombo.addItems(_LANG_LABELS)
            saved = str(cfg.dubbing_index_tts_lang.value or "auto")
            index = _LANG_VALUES.index(saved) if saved in _LANG_VALUES else 0
            self.langCombo.setCurrentIndex(index)
            self.langCombo.setEnabled(True)
        else:
            self.langCombo.addItem("中文 / English")
            self.langCombo.setCurrentIndex(0)
            self.langCombo.setEnabled(False)
        self.langCombo.blockSignals(False)
        common = "首次试听/配音会加载模型（首次可能需要 1～3 分钟）；模型使用 Index-TTS 自己的虚拟环境，不会装入 VideoCaptioner 运行时。"
        if is_v25:
            self.indexHint.setText(
                "IndexTTS 2.5 支持中文、英文、日语、西班牙语和阿拉伯语。" + common
            )
        else:
            self.indexHint.setText("IndexTTS 2.0 仅支持中文和英文。" + common)

    def _on_provider_changed(self, _index: int) -> None:
        cfg.set(cfg.dubbing_provider, self._provider())
        self._apply_provider_visibility()

    def _on_edge_voice_changed(self, index: int) -> None:
        if 0 <= index < len(EDGE_VOICES):
            cfg.set(cfg.dubbing_edge_voice, EDGE_VOICES[index][1])

    def _on_index_lang_changed(self, index: int) -> None:
        if 0 <= index < len(_LANG_VALUES):
            cfg.set(cfg.dubbing_index_tts_lang, _LANG_VALUES[index])

    def _on_index_model_changed(self, index: int) -> None:
        if 0 <= index < len(_MODEL_VALUES):
            cfg.set(cfg.dubbing_index_tts_model, _MODEL_VALUES[index])
        self._apply_model_visibility()

    def _on_ref_audio_edited(self) -> None:
        cfg.set(cfg.dubbing_index_tts_ref_audio, self.refAudioEdit.text().strip())

    def _on_mix_changed(self, checked: bool) -> None:
        cfg.set(cfg.dubbing_mix_original, bool(checked))
        self._update_volume_state()

    def _update_volume_state(self) -> None:
        self.volumeSpin.setEnabled(self.mixCheck.isChecked())

    # ------------------------------------------------------------------ drag & drop
    def dragEnterEvent(self, event) -> None:
        files = _dropped_local_files(event)
        supported = _SUBTITLE_EXTS | _VIDEO_EXTS | _AUDIO_EXTS
        if any(path.suffix.lower() in supported for path in files):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        files = _dropped_local_files(event)
        got_subtitle = got_video = got_audio = False
        for path in files:
            suffix = path.suffix.lower()
            if suffix in _SUBTITLE_EXTS and not got_subtitle:
                self.subtitleEdit.setText(str(path))
                got_subtitle = True
            elif suffix in _VIDEO_EXTS and not got_video:
                self.videoEdit.setText(str(path))
                got_video = True
            elif suffix in _AUDIO_EXTS and not got_audio:
                self.refAudioEdit.setText(str(path))
                got_audio = True
        if got_audio:
            self._on_ref_audio_edited()
        if got_subtitle or got_video or got_audio:
            event.acceptProposedAction()
        else:
            event.ignore()

    def _choose_subtitle(self) -> None:
        formats = " ".join(f"*.{fmt.value}" for fmt in SupportedSubtitleFormats)
        path, _ = QFileDialog.getOpenFileName(
            self, "选择字幕文件", "", f"字幕文件 ({formats})"
        )
        if path:
            self.subtitleEdit.setText(path)

    def _choose_video(self) -> None:
        formats = " ".join(f"*.{fmt.value}" for fmt in SupportedVideoFormats)
        path, _ = QFileDialog.getOpenFileName(
            self, "选择视频文件", "", f"视频文件 ({formats})"
        )
        if path:
            self.videoEdit.setText(path)

    def _choose_ref_audio(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择参考音频", "", _AUDIO_FILTER
        )
        if path:
            self.refAudioEdit.setText(path)
            self._on_ref_audio_edited()

    def _choose_index_dir(self) -> None:
        current = (
            str(cfg.dubbing_index_tts_dir.value or "").strip()
            or str(resolve_index_tts_home())
        )
        path = QFileDialog.getExistingDirectory(self, "选择 Index-TTS 项目目录", current)
        if path:
            cfg.set(cfg.dubbing_index_tts_dir, path)
            self.indexDirEdit.setText(path)
            self.indexDirEdit.setToolTip(path)

    def _validate_index_ready(self) -> bool:
        ref = self.refAudioEdit.text().strip()
        if not ref:
            self._warn("请选择 IndexTTS 参考音频")
            return False
        if not Path(ref).is_file():
            self._warn(f"参考音频不存在：{ref}")
            return False
        home = str(cfg.dubbing_index_tts_dir.value or "").strip()
        version = _MODEL_VALUES[self.modelCombo.currentIndex()]
        missing = index_tts_ready(home, version)
        if missing:
            self._warn(missing)
            return False
        return True

    def _make_speech_provider_config(self) -> SpeechProviderConfig:
        dub_cfg = build_dubbing_config(cfg, provider=self._provider())
        return SpeechProviderConfig(
            provider=dub_cfg.provider,
            voice=dub_cfg.voice,
            response_format="wav" if dub_cfg.provider == "index_tts" else "mp3",
            index_tts_home=dub_cfg.index_tts_home,
            index_tts_model_version=dub_cfg.index_tts_model_version,
            index_tts_language=dub_cfg.index_tts_language,
            index_tts_device=dub_cfg.index_tts_device,
        )

    def _on_preview(self) -> None:
        if self._preview_thread and self._preview_thread.isRunning():
            return
        text = self.trialEdit.text().strip()
        if not text:
            self._warn("请输入试听文案")
            return
        if self._provider() == "index_tts":
            if not self._validate_index_ready():
                return
            voice = self.refAudioEdit.text().strip()
            clone_audio = voice
        else:
            voice = EDGE_VOICES[max(0, self.edgeVoiceCombo.currentIndex())][1]
            clone_audio = None

        if self._last_preview_path:
            try:
                shutil.rmtree(Path(self._last_preview_path).parent, ignore_errors=True)
            except Exception:
                pass
            self._last_preview_path = None

        main_cfg = self._make_speech_provider_config()
        speech_cfg = SpeechProviderConfig(
            provider=main_cfg.provider,
            voice=voice,
            index_tts_home=main_cfg.index_tts_home,
            index_tts_model_version=main_cfg.index_tts_model_version,
            index_tts_language=main_cfg.index_tts_language,
            index_tts_device=main_cfg.index_tts_device,
        )
        self.previewBtn.setEnabled(False)
        self.previewBtn.setText("生成中…")
        self.statusLabel.setText("正在生成试听")
        if self._provider() == "index_tts":
            self.statusLabel.setText("正在加载 IndexTTS 模型")
            InfoBar.info(
                title="正在加载 IndexTTS 模型",
                content="首次试听可能需要 1～3 分钟，请稍候",
                duration=4000,
                position=InfoBarPosition.TOP,
                parent=self,
            )
        self._preview_thread = TTSVoicePreviewThread(
            speech_cfg, text, voice=voice, clone_audio_path=clone_audio, parent=self
        )
        self._preview_thread.finished.connect(self._on_preview_finished)
        self._preview_thread.error.connect(self._on_preview_error)
        self._preview_thread.start()

    def _on_preview_finished(self, path: str) -> None:
        self.previewBtn.setEnabled(True)
        self.previewBtn.setText("试听")
        self.statusLabel.setText("试听已生成")
        self._last_preview_path = path
        try:
            self._player.setMedia(QMediaContent(QUrl.fromLocalFile(path)))
            self._player.setVolume(80)
            self._player.play()
        except Exception:
            pass
        InfoBar.success(
            title="试听已生成",
            content="正在播放试听音频",
            duration=2500,
            position=InfoBarPosition.TOP,
            parent=self,
        )

    def _on_preview_error(self, message: str) -> None:
        self.previewBtn.setEnabled(True)
        self.previewBtn.setText("试听")
        self.statusLabel.setText("试听失败")
        self._warn(f"试听失败：{message}")

    def _set_busy(self, busy: bool) -> None:
        self.startBtn.setEnabled(not busy)
        self.previewBtn.setEnabled(not busy)
        self.subtitleBtn.setEnabled(not busy)
        self.videoBtn.setEnabled(not busy)
        self.providerCombo.setEnabled(not busy)
        self.edgeVoiceCombo.setEnabled(not busy)
        self.indexDirBtn.setEnabled(not busy)

    def _on_start(self) -> None:
        if self._preview_thread and self._preview_thread.isRunning():
            self._warn("正在生成试听，请稍候再开始配音")
            return
        subtitle = self.subtitleEdit.text().strip()
        video = self.videoEdit.text().strip()
        if not subtitle:
            self._warn("请选择字幕文件")
            return
        if not Path(subtitle).is_file():
            self._warn(f"字幕文件不存在：{subtitle}")
            return
        if video and not Path(video).is_file():
            self._warn(f"视频文件不存在：{video}")
            return
        provider = self._provider()
        if provider == "index_tts" and not self._validate_index_ready():
            return

        if provider == "edge":
            voice = EDGE_VOICES[max(0, self.edgeVoiceCombo.currentIndex())][1]
            dub_cfg = build_dubbing_config(cfg, provider="edge", voice=voice)
        else:
            ref = self.refAudioEdit.text().strip()
            dub_cfg = build_dubbing_config(cfg, provider="index_tts", ref_audio=ref)

        subtitle_path = Path(subtitle)
        video_path = Path(video) if video else None
        if video_path:
            audio_out = video_path.with_name(f"{video_path.stem}.dubbed.wav")
            video_out = video_path.with_name(f"{video_path.stem}.dubbed.mp4")
        else:
            audio_out = subtitle_path.with_name(f"{subtitle_path.stem}.dubbed.wav")
            video_out = None

        self._last_output_dir = str(audio_out.parent)
        task = DubbingTask(
            subtitle_path=str(subtitle_path),
            video_path=str(video_path) if video_path else None,
            audio_output_path=str(audio_out),
            video_output_path=str(video_out) if video_out else None,
            config=dub_cfg,
            result=None,
        )
        self.progressBar.setValue(0)
        self.statusLabel.setText("开始配音")
        self._set_busy(True)
        self._dubbing_thread = DubbingThread(task, self)
        self._dubbing_thread.progress.connect(self._on_dubbing_progress)
        self._dubbing_thread.finished.connect(self._on_dubbing_finished)
        self._dubbing_thread.error.connect(self._on_dubbing_error)
        self._dubbing_thread.start()

    def _on_dubbing_progress(self, percent: int, message: str) -> None:
        self.progressBar.setValue(max(0, min(100, int(percent))))
        self.statusLabel.setText(str(message))

    def _on_dubbing_finished(self, task: DubbingTask) -> None:
        self._set_busy(False)
        self.progressBar.setValue(100)
        self.statusLabel.setText("配音完成")
        result = task.result
        if result:
            self._last_output_dir = str(result.audio_path.parent)
        content = "配音已完成，已保存到输出目录"
        if result and result.video_path:
            content = "配音音轨和配音视频已生成"
        if result and result.warnings:
            content += f"（{len(result.warnings)} 句超出目标时长）"
        InfoBar.success(
            title="配音完成",
            content=content,
            duration=4000,
            position=InfoBarPosition.TOP,
            parent=self,
        )

    def _on_dubbing_error(self, message: str) -> None:
        self._set_busy(False)
        self.progressBar.setValue(0)
        self.statusLabel.setText("配音失败")
        InfoBar.error(
            title="配音失败",
            content=str(message),
            duration=8000,
            position=InfoBarPosition.TOP,
            parent=self,
        )

    def _open_output_dir(self) -> None:
        if self._last_output_dir and Path(self._last_output_dir).is_dir():
            open_folder(self._last_output_dir)
            return
        subtitle = self.subtitleEdit.text().strip()
        video = self.videoEdit.text().strip()
        for candidate in (video, subtitle):
            if candidate and Path(candidate).is_file():
                open_folder(str(Path(candidate).parent))
                return
        self._warn("还没有可打开的输出目录")

    def _warn(self, message: str) -> None:
        InfoBar.warning(
            title="提示",
            content=message,
            duration=5000,
            position=InfoBarPosition.TOP,
            parent=self,
        )
