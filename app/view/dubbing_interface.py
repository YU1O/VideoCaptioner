"""配音页：按现有界面风格选择字幕、提供商/音色、试听并生成配音。"""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

from PyQt5.QtCore import Qt, QStandardPaths, QUrl
from PyQt5.QtMultimedia import QMediaContent, QMediaPlayer
from PyQt5.QtWidgets import (
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLineEdit as QLineEditBase,
    QMessageBox,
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
    EditableComboBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SegmentedWidget,
    SubtitleLabel,
    TextEdit,
)

from app.common.config import cfg
from app.common.local_paths import get_voice_presets_dir, resolve_index_tts_home
from app.components.CollapsibleCard import CollapsibleCard
from app.components.VoicePresetCombo import VoicePresetCombo
from app.core.dubbing import (
    DubbingTask,
    SpeakerProfile,
    build_dubbing_config,
    load_dubbing_segments,
    parse_speaker_profiles,
)
from app.core.dubbing.audio import probe_audio_duration_ms
from app.core.dubbing.voice_presets import (
    is_voice_preset_path,
    save_voice_preset,
)
from app.core.entities import SupportedSubtitleFormats, SupportedVideoFormats
from app.core.tts import (
    EDGE_VOICES,
    GEMINI_DEFAULT_BASE,
    GEMINI_DEFAULT_VOICE,
    GEMINI_MODEL,
    GEMINI_VOICES,
    OPENAI_TTS_DEFAULT_BASE,
    OPENAI_TTS_DEFAULT_MODEL,
    OPENAI_TTS_DEFAULT_VOICE,
    OPENAI_TTS_VOICES,
    SILICONFLOW_DEFAULT_BASE,
    SILICONFLOW_DEFAULT_VOICE,
    SILICONFLOW_MODEL,
    SILICONFLOW_VOICES,
    SpeechProviderConfig,
    index_tts_ready,
)
from app.core.utils.platform_utils import open_folder
from app.thread.dubbing_thread import DubbingThread, TTSVoicePreviewThread
from app.view.voice_design_dialog import VoiceDesignDialog

_AUDIO_FILTER = "音频文件 (*.wav *.mp3 *.flac *.m4a *.ogg *.opus)"
_SUBTITLE_EXTS = {f".{fmt.value}" for fmt in SupportedSubtitleFormats} | {".json"}
_VIDEO_EXTS = {f".{fmt.value}" for fmt in SupportedVideoFormats}
_AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".opus"}
_TEXT_EXTS = {".txt"}
_LANG_VALUES = ["auto", "ZH", "EN", "JA", "ES", "AR"]
_LANG_LABELS = ["自动判断", "中文", "English", "日本語", "西班牙语", "阿拉伯语"]
_MODEL_VALUES = ["2.5", "2"]
_MODEL_LABELS = ["IndexTTS 2.5", "IndexTTS 2.0"]
_PROVIDER_VALUES = ["edge", "index_tts", "siliconflow", "gemini", "openai"]
_PROVIDER_LABELS = [
    "Edge 免费配音",
    "IndexTTS",
    "SiliconFlow CosyVoice",
    "Google Gemini TTS",
    "OpenAI 兼容 TTS",
]
_PROVIDER_HINTS = {
    "edge": "免 API Key，适合快速生成中文或英文配音",
    "index_tts": "使用参考音频克隆音色，无需联网付费",
    "siliconflow": "云端 CosyVoice2，支持预设音色与参考音频克隆，需要 API Key",
    "gemini": "Google Gemini TTS，支持预置音色与风格提示，不支持克隆",
    "openai": "使用自定义接口地址和 API Key，支持 OpenAI 及兼容 /audio/speech 的服务",
}


def _read_text_with_fallback(path: Path) -> str:
    """读取 TXT：优先带 BOM 的 UTF-16 / UTF-8，失败再按 GB18030 解码。"""
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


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
        self._input_mode = "subtitle"
        self._player = QMediaPlayer(self)
        self._speaker_rows: list[dict] = []
        self._speaker_parse_cache: tuple[tuple, list[str]] | None = None

        self._build_ui()
        self._load_values()
        self._bind_signals()
        self._apply_provider_visibility()
        self._apply_model_visibility()
        self._update_ref_audio_info(
            self.indexRefCombo,
            self.indexRefInfoLabel,
            self.indexRefPlayBtn,
            self.indexSavePresetBtn,
        )
        self._update_ref_audio_info(
            self.sfRefCombo,
            self.sfRefInfoLabel,
            self.sfRefPlayBtn,
            self.sfSavePresetBtn,
            empty_text="未选择参考音频，将使用预设音色",
        )
        self._update_options_summary()
        self._refresh_speakers()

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

        head_row = QHBoxLayout()
        head_row.setSpacing(12)
        titles = QVBoxLayout()
        titles.setSpacing(3)
        self.titleLabel = SubtitleLabel("配音", self)
        self.subtitleLabel = CaptionLabel(
            "根据字幕生成配音音轨，可选合入视频；也可以直接粘贴文本朗读",
            self,
        )
        self.subtitleLabel.setWordWrap(True)
        titles.addWidget(self.titleLabel)
        titles.addWidget(self.subtitleLabel)
        head_row.addLayout(titles, 1)

        self.modePivot = SegmentedWidget(self)
        self.modePivot.addItem(
            routeKey="subtitle_mode",
            text="字幕配音",
            onClick=lambda: self._set_input_mode("subtitle"),
        )
        self.modePivot.addItem(
            routeKey="text_mode",
            text="文本朗读",
            onClick=lambda: self._set_input_mode("text"),
        )
        self.modePivot.setMinimumWidth(200)
        self.modePivot.setCurrentItem("subtitle_mode")
        head_row.addWidget(self.modePivot, 0, Qt.AlignVCenter)
        root.addLayout(head_row)

        self.filesCard = self._build_files_card()
        self.textCard = self._build_text_card()
        root.addWidget(self.filesCard)
        root.addWidget(self.textCard)
        root.addWidget(self._build_voice_card())
        root.addWidget(self._build_speakers_card())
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
        self.subtitleEdit = _FileDropLineEdit(
            card, _SUBTITLE_EXTS, self._on_subtitle_edited
        )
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

    def _build_text_card(self) -> CardWidget:
        card = CardWidget(self)
        layout = QGridLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setHorizontalSpacing(12)
        layout.setVerticalSpacing(10)
        layout.setColumnStretch(1, 1)

        layout.addWidget(BodyLabel("朗读文本", card), 0, 0)
        layout.addWidget(CaptionLabel("直接粘贴整段文字", card), 0, 1)
        self.readTxtBtn = PushButton(FIF.FOLDER, "读取 TXT", card)
        layout.addWidget(self.readTxtBtn, 0, 2, Qt.AlignRight)

        self.textInput = TextEdit(card)
        self.textInput.setAcceptDrops(False)
        self.textInput.setMinimumHeight(180)
        self.textInput.setPlaceholderText(
            "把要朗读的整段文本粘贴到这里；整段一次交给所选引擎合成，不拆句、不额外加停顿"
        )
        layout.addWidget(self.textInput, 1, 0, 1, 3)

        layout.addWidget(BodyLabel("输出音频", card), 2, 0)
        self.textOutputEdit = LineEdit(card)
        self.textOutputEdit.setClearButtonEnabled(True)
        self.textOutputEdit.setPlaceholderText("留空则保存到桌面（自动命名 .wav）")
        layout.addWidget(self.textOutputEdit, 2, 1)
        self.textOutputBtn = PushButton(FIF.SAVE, "浏览…", card)
        layout.addWidget(self.textOutputBtn, 2, 2)

        hint = CaptionLabel(
            "文本朗读只生成音频，不合入视频；文本原样交给模型处理，不按句或空行自动分段。",
            card,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint, 3, 0, 1, 3)
        card.setVisible(False)
        return card

    def _build_voice_card(self) -> CardWidget:
        card = CardWidget(self)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        provider_row = QHBoxLayout()
        provider_row.setSpacing(12)
        provider_row.addWidget(BodyLabel("配音引擎", card))
        self.providerCombo = ComboBox(card)
        self.providerCombo.addItems(_PROVIDER_LABELS)
        self.providerCombo.setMinimumWidth(220)
        provider_row.addWidget(self.providerCombo)
        provider_row.addStretch(1)
        layout.addLayout(provider_row)
        self.providerHint = CaptionLabel(card)
        self.providerHint.setWordWrap(True)
        layout.addWidget(self.providerHint)

        layout.addWidget(self._build_edge_panel(card))
        layout.addWidget(self._build_index_panel(card))
        layout.addWidget(self._build_siliconflow_panel(card))
        layout.addWidget(self._build_gemini_panel(card))
        layout.addWidget(self._build_openai_panel(card))

        # 通用音色工具：设计新音色、管理预设目录
        tools_row = QHBoxLayout()
        tools_row.setSpacing(8)
        self.designVoiceBtn = PushButton(FIF.ADD, "设计新音色…", card)
        self.openPresetsBtn = PushButton(FIF.FOLDER, "打开预设音色目录", card)
        tools_row.addWidget(self.designVoiceBtn)
        tools_row.addWidget(self.openPresetsBtn)
        preset_hint = CaptionLabel(
            "参考音频下拉来自程序目录 voice_presets；下次启动默认不保留上次选择。",
            card,
        )
        preset_hint.setWordWrap(True)
        tools_row.addWidget(preset_hint, 1)
        layout.addLayout(tools_row)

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

    @staticmethod
    def _panel_grid(panel: QWidget, columns: int = 4) -> QGridLayout:
        grid = QGridLayout(panel)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        if columns >= 4:
            grid.setColumnStretch(3, 1)
        return grid

    def _build_reference_buttons(self, parent: QWidget) -> tuple[PushButton, PushButton]:
        play_btn = PushButton(FIF.PLAY, "试听", parent)
        play_btn.setEnabled(False)
        save_btn = PushButton(FIF.SAVE, "保存为预设", parent)
        save_btn.setEnabled(False)
        save_btn.setToolTip("把当前参考音频复制到程序目录的 voice_presets 文件夹")
        return play_btn, save_btn

    def _build_edge_panel(self, card: CardWidget) -> QWidget:
        self.edgePanel = QWidget(card)
        edge_layout = self._panel_grid(self.edgePanel)
        edge_layout.addWidget(BodyLabel("音色", self.edgePanel), 0, 0)
        self.edgeVoiceCombo = ComboBox(self.edgePanel)
        for label, voice_id in EDGE_VOICES:
            self.edgeVoiceCombo.addItem(label, userData=voice_id)
        edge_layout.addWidget(self.edgeVoiceCombo, 0, 1, 1, 3)
        return self.edgePanel

    def _build_index_panel(self, card: CardWidget) -> QWidget:
        self.indexPanel = QWidget(card)
        grid = self._panel_grid(self.indexPanel)

        grid.addWidget(BodyLabel("参考音频", self.indexPanel), 0, 0)
        self.indexRefCombo = VoicePresetCombo(
            self.indexPanel, empty_label="选择预设音色，或拖入/浏览外部音频"
        )
        grid.addWidget(self.indexRefCombo, 0, 1, 1, 3)

        self.indexRefInfoLabel = CaptionLabel("未选择参考音频", self.indexPanel)
        self.indexRefInfoLabel.setWordWrap(True)
        grid.addWidget(self.indexRefInfoLabel, 1, 1, 1, 2)
        self.indexRefPlayBtn, self.indexSavePresetBtn = self._build_reference_buttons(
            self.indexPanel
        )
        index_btns = QHBoxLayout()
        index_btns.setSpacing(8)
        index_btns.addStretch(1)
        index_btns.addWidget(self.indexRefPlayBtn)
        index_btns.addWidget(self.indexSavePresetBtn)
        grid.addLayout(index_btns, 1, 3)

        run_row = QHBoxLayout()
        run_row.setSpacing(8)
        run_row.addWidget(CaptionLabel("模型版本", self.indexPanel))
        self.modelCombo = ComboBox(self.indexPanel)
        self.modelCombo.addItems(_MODEL_LABELS)
        run_row.addWidget(self.modelCombo)
        run_row.addSpacing(8)
        self.langLabel = BodyLabel("朗读语言", self.indexPanel)
        run_row.addWidget(self.langLabel)
        self.langCombo = ComboBox(self.indexPanel)
        self.langCombo.addItems(_LANG_LABELS)
        run_row.addWidget(self.langCombo)
        run_row.addStretch(1)
        self.indexDirBtn = PushButton(FIF.FOLDER, "IndexTTS 目录", self.indexPanel)
        self.indexDirBtn.setToolTip("点击选择 Index-TTS 项目目录")
        run_row.addWidget(self.indexDirBtn)
        grid.addWidget(BodyLabel("运行设置", self.indexPanel), 2, 0)
        grid.addLayout(run_row, 2, 1, 1, 3)

        self.indexHint = CaptionLabel(
            "首次试听/配音会加载 IndexTTS 模型（约 1～3 分钟），使用 Index-TTS 自己的虚拟环境。",
            self.indexPanel,
        )
        self.indexHint.setWordWrap(True)
        grid.addWidget(self.indexHint, 3, 0, 1, 4)
        return self.indexPanel

    def _build_siliconflow_panel(self, card: CardWidget) -> QWidget:
        self.siliconflowPanel = QWidget(card)
        grid = self._panel_grid(self.siliconflowPanel)

        grid.addWidget(BodyLabel("API Key", self.siliconflowPanel), 0, 0)
        self.sfApiKeyEdit = LineEdit(self.siliconflowPanel)
        self.sfApiKeyEdit.setEchoMode(QLineEditBase.Password)
        self.sfApiKeyEdit.setPlaceholderText(
            "SiliconFlow API Key（也可用环境变量 SILICONFLOW_API_KEY）"
        )
        grid.addWidget(self.sfApiKeyEdit, 0, 1, 1, 3)

        grid.addWidget(BodyLabel("接口地址", self.siliconflowPanel), 1, 0)
        self.sfApiBaseEdit = LineEdit(self.siliconflowPanel)
        self.sfApiBaseEdit.setPlaceholderText(SILICONFLOW_DEFAULT_BASE)
        grid.addWidget(self.sfApiBaseEdit, 1, 1)
        grid.addWidget(BodyLabel("模型", self.siliconflowPanel), 1, 2)
        self.sfModelEdit = LineEdit(self.siliconflowPanel)
        self.sfModelEdit.setPlaceholderText(SILICONFLOW_MODEL)
        grid.addWidget(self.sfModelEdit, 1, 3)

        grid.addWidget(BodyLabel("预设音色", self.siliconflowPanel), 2, 0)
        self.sfVoiceCombo = ComboBox(self.siliconflowPanel)
        for label, voice_id in SILICONFLOW_VOICES:
            self.sfVoiceCombo.addItem(label, userData=voice_id)
        grid.addWidget(self.sfVoiceCombo, 2, 1, 1, 3)

        grid.addWidget(BodyLabel("参考音频", self.siliconflowPanel), 3, 0)
        self.sfRefCombo = VoicePresetCombo(
            self.siliconflowPanel,
            empty_label="留空使用上方预设音色（克隆时选择音频）",
        )
        grid.addWidget(self.sfRefCombo, 3, 1, 1, 3)

        self.sfRefInfoLabel = CaptionLabel(
            "未选择参考音频，将使用预设音色", self.siliconflowPanel
        )
        self.sfRefInfoLabel.setWordWrap(True)
        grid.addWidget(self.sfRefInfoLabel, 4, 1, 1, 2)
        self.sfRefPlayBtn, self.sfSavePresetBtn = self._build_reference_buttons(
            self.siliconflowPanel
        )
        sf_btns = QHBoxLayout()
        sf_btns.setSpacing(8)
        sf_btns.addStretch(1)
        sf_btns.addWidget(self.sfRefPlayBtn)
        sf_btns.addWidget(self.sfSavePresetBtn)
        grid.addLayout(sf_btns, 4, 3)

        grid.addWidget(BodyLabel("参考原文", self.siliconflowPanel), 5, 0)
        self.sfCloneTextEdit = LineEdit(self.siliconflowPanel)
        self.sfCloneTextEdit.setPlaceholderText("参考音频中朗读的原文；使用克隆时必填")
        grid.addWidget(self.sfCloneTextEdit, 5, 1, 1, 3)

        hint = CaptionLabel(
            "填写参考音频和原文后使用克隆；留空则使用上方预设音色。",
            self.siliconflowPanel,
        )
        hint.setWordWrap(True)
        grid.addWidget(hint, 6, 0, 1, 4)
        return self.siliconflowPanel

    def _build_gemini_panel(self, card: CardWidget) -> QWidget:
        self.geminiPanel = QWidget(card)
        grid = self._panel_grid(self.geminiPanel)

        grid.addWidget(BodyLabel("API Key", self.geminiPanel), 0, 0)
        self.geminiApiKeyEdit = LineEdit(self.geminiPanel)
        self.geminiApiKeyEdit.setEchoMode(QLineEditBase.Password)
        self.geminiApiKeyEdit.setPlaceholderText(
            "Gemini API Key（也可用环境变量 GEMINI_API_KEY）"
        )
        grid.addWidget(self.geminiApiKeyEdit, 0, 1, 1, 3)

        grid.addWidget(BodyLabel("接口地址", self.geminiPanel), 1, 0)
        self.geminiApiBaseEdit = LineEdit(self.geminiPanel)
        self.geminiApiBaseEdit.setPlaceholderText(GEMINI_DEFAULT_BASE)
        grid.addWidget(self.geminiApiBaseEdit, 1, 1)
        grid.addWidget(BodyLabel("模型", self.geminiPanel), 1, 2)
        self.geminiModelEdit = LineEdit(self.geminiPanel)
        self.geminiModelEdit.setPlaceholderText(GEMINI_MODEL)
        grid.addWidget(self.geminiModelEdit, 1, 3)

        grid.addWidget(BodyLabel("音色", self.geminiPanel), 2, 0)
        self.geminiVoiceCombo = ComboBox(self.geminiPanel)
        for label, voice_name in GEMINI_VOICES:
            self.geminiVoiceCombo.addItem(label, userData=voice_name)
        grid.addWidget(self.geminiVoiceCombo, 2, 1, 1, 3)

        hint = CaptionLabel(
            "Gemini TTS 不支持参考音频克隆；可在下方“高级设置”填写风格提示。",
            self.geminiPanel,
        )
        hint.setWordWrap(True)
        grid.addWidget(hint, 3, 0, 1, 4)
        return self.geminiPanel

    def _build_openai_panel(self, card: CardWidget) -> QWidget:
        self.openaiPanel = QWidget(card)
        grid = self._panel_grid(self.openaiPanel)

        grid.addWidget(BodyLabel("API Key", self.openaiPanel), 0, 0)
        self.openaiApiKeyEdit = LineEdit(self.openaiPanel)
        self.openaiApiKeyEdit.setEchoMode(QLineEditBase.Password)
        self.openaiApiKeyEdit.setPlaceholderText(
            "OpenAI 或兼容服务 API Key（也可用环境变量 OPENAI_API_KEY；自建服务可留空）"
        )
        grid.addWidget(self.openaiApiKeyEdit, 0, 1, 1, 3)

        grid.addWidget(BodyLabel("接口地址", self.openaiPanel), 1, 0)
        self.openaiApiBaseEdit = LineEdit(self.openaiPanel)
        self.openaiApiBaseEdit.setPlaceholderText(
            f"{OPENAI_TTS_DEFAULT_BASE}（填到 /v1 即可，也可填完整 /audio/speech 地址）"
        )
        grid.addWidget(self.openaiApiBaseEdit, 1, 1)
        grid.addWidget(BodyLabel("模型", self.openaiPanel), 1, 2)
        self.openaiModelEdit = LineEdit(self.openaiPanel)
        self.openaiModelEdit.setPlaceholderText(
            f"{OPENAI_TTS_DEFAULT_MODEL}（例如 gpt-4o-mini-tts 或兼容服务模型名）"
        )
        grid.addWidget(self.openaiModelEdit, 1, 3)

        grid.addWidget(BodyLabel("音色", self.openaiPanel), 2, 0)
        self.openaiVoiceCombo = EditableComboBox(self.openaiPanel)
        for label, voice in OPENAI_TTS_VOICES:
            self.openaiVoiceCombo.addItem(label, userData=voice)
        self.openaiVoiceCombo.setPlaceholderText(
            f"{OPENAI_TTS_DEFAULT_VOICE}；可下拉选择或输入兼容服务的自定义音色"
        )
        grid.addWidget(self.openaiVoiceCombo, 2, 1, 1, 3)

        hint = CaptionLabel(
            "兼容 OpenAI /audio/speech 的 TTS 服务；高级设置里的语速会作为 speed 参数传给接口，不支持参考音频克隆。",
            self.openaiPanel,
        )
        hint.setWordWrap(True)
        grid.addWidget(hint, 3, 0, 1, 4)
        return self.openaiPanel

    def _build_speakers_card(self) -> CollapsibleCard:
        card = CollapsibleCard("多说话人配音", self, expanded=False)
        self.speakersCard = card
        self.speakersHint = CaptionLabel(card)
        self.speakersHint.setWordWrap(True)
        card.contentLayout.addWidget(self.speakersHint)
        self.speakersContainer = QWidget(card)
        self.speakersRowsLayout = QVBoxLayout(self.speakersContainer)
        self.speakersRowsLayout.setContentsMargins(0, 0, 0, 0)
        self.speakersRowsLayout.setSpacing(6)
        card.contentLayout.addWidget(self.speakersContainer)
        card.setVisible(False)
        return card

    def _build_options_card(self) -> CollapsibleCard:
        card = CollapsibleCard("高级设置", self, expanded=False)
        self.optionsCard = card
        content = QWidget(card)
        layout = QGridLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(18)
        layout.setVerticalSpacing(10)
        layout.setColumnStretch(0, 1)
        layout.setColumnStretch(1, 1)

        self.fitCheck = CheckBox("超时自动适度加速", content)
        self.fitCheck.setToolTip(
            "短句保持自然语速；仅在超过字幕时间时小幅加速（最高约 1.4 倍），并避免压到下一句造成叠音"
        )
        layout.addWidget(self.fitCheck, 0, 0)

        self.rewriteCheck = CheckBox("用 LLM 压缩过长台词", content)
        self.rewriteCheck.setToolTip("只改写配音文本，不修改原字幕文件；使用当前配置的 LLM")
        layout.addWidget(self.rewriteCheck, 0, 1)

        speed_row = QHBoxLayout()
        speed_row.setSpacing(8)
        speed_row.addWidget(BodyLabel("语速", content))
        self.speedSpin = QDoubleSpinBox(content)
        self.speedSpin.setRange(0.5, 2.0)
        self.speedSpin.setSingleStep(0.05)
        self.speedSpin.setDecimals(2)
        self.speedSpin.setSuffix("×")
        self.speedSpin.setFixedWidth(96)
        self.speedSpin.setToolTip(
            "全局语速倍率：Edge / SiliconFlow 直接交给接口；IndexTTS / Gemini 在合成后变速"
        )
        speed_row.addWidget(self.speedSpin)
        speed_row.addStretch(1)
        layout.addLayout(speed_row, 1, 0)

        gain_row = QHBoxLayout()
        gain_row.setSpacing(8)
        gain_row.addWidget(BodyLabel("音量增益", content))
        self.gainSpin = QDoubleSpinBox(content)
        self.gainSpin.setRange(-10.0, 10.0)
        self.gainSpin.setSingleStep(0.5)
        self.gainSpin.setDecimals(1)
        self.gainSpin.setSuffix(" dB")
        self.gainSpin.setFixedWidth(96)
        self.gainSpin.setToolTip("不改变时间轴，只调整合成音量；0 为不增不减")
        gain_row.addWidget(self.gainSpin)
        gain_row.addStretch(1)
        layout.addLayout(gain_row, 1, 1)

        self.mixCheck = CheckBox("混入原声（不替换原声）", content)
        self.mixCheck.setToolTip("勾选后保留视频原声并与配音混合；不勾选则完全替换原声")
        layout.addWidget(self.mixCheck, 2, 0)

        self.volumeWidget = QWidget(content)
        volume_row = QHBoxLayout(self.volumeWidget)
        volume_row.setContentsMargins(0, 0, 0, 0)
        volume_row.setSpacing(8)
        volume_row.addWidget(BodyLabel("原声音量", self.volumeWidget))
        self.volumeSpin = QSpinBox(self.volumeWidget)
        self.volumeSpin.setRange(0, 100)
        self.volumeSpin.setSuffix("%")
        self.volumeSpin.setFixedWidth(96)
        volume_row.addWidget(self.volumeSpin)
        volume_row.addStretch(1)
        layout.addWidget(self.volumeWidget, 2, 1)

        self.duckCheck = CheckBox("配音时压低原声（闪避）", content)
        self.duckCheck.setToolTip("保留原声作背景，但检测到配音时自动压低原声音量")
        layout.addWidget(self.duckCheck, 3, 0)

        self.styleWidget = QWidget(content)
        style_row = QHBoxLayout(self.styleWidget)
        style_row.setContentsMargins(0, 0, 0, 0)
        style_row.setSpacing(8)
        style_row.addWidget(BodyLabel("风格提示", self.styleWidget))
        self.stylePromptEdit = LineEdit(self.styleWidget)
        self.stylePromptEdit.setPlaceholderText(
            "例如：自然、清晰地朗读，语速适中（SiliconFlow / Gemini 生效）"
        )
        style_row.addWidget(self.stylePromptEdit, 1)
        layout.addWidget(self.styleWidget, 4, 0, 1, 2)

        card.contentLayout.addWidget(content)
        return card

    # -------------------------------------------------------------- values
    def _provider_index(self, provider: str) -> int:
        return _PROVIDER_VALUES.index(provider) if provider in _PROVIDER_VALUES else 0

    def _current_model_value(self) -> str:
        index = self.modelCombo.currentIndex()
        if 0 <= index < len(_MODEL_VALUES):
            return _MODEL_VALUES[index]
        return _MODEL_VALUES[0]

    def _load_values(self) -> None:
        provider = str(cfg.dubbing_provider.value or "edge")
        self.providerCombo.setCurrentIndex(self._provider_index(provider))

        edge_voice = str(cfg.dubbing_edge_voice.value or EDGE_VOICES[0][1])
        voice_index = self._find_combo_data(self.edgeVoiceCombo, edge_voice)
        if voice_index < 0:
            self.edgeVoiceCombo.addItem(f"自定义音色（{edge_voice}）", userData=edge_voice)
            voice_index = self.edgeVoiceCombo.count() - 1
        self.edgeVoiceCombo.setCurrentIndex(voice_index)

        # 参考音频默认清空，不恢复上次选择；预设音色从下拉里重新选
        self.indexRefCombo.set_path("", emit=False)
        self.sfRefCombo.set_path("", emit=False)
        self.sfCloneTextEdit.clear()
        configured_dir = str(cfg.dubbing_index_tts_dir.value or "").strip()
        display_dir = configured_dir or str(resolve_index_tts_home())
        self.indexDirBtn.setToolTip(
            f"当前 IndexTTS 目录：{display_dir}\n点击选择其他目录"
        )

        lang = str(cfg.dubbing_index_tts_lang.value or "auto")
        self.langCombo.setCurrentIndex(
            _LANG_VALUES.index(lang) if lang in _LANG_VALUES else 0
        )
        model = str(cfg.dubbing_index_tts_model.value or "2.5")
        self.modelCombo.setCurrentIndex(
            _MODEL_VALUES.index(model) if model in _MODEL_VALUES else 0
        )

        self.sfApiKeyEdit.setText(str(cfg.dubbing_siliconflow_api_key.value or ""))
        self.sfApiBaseEdit.setText(
            str(cfg.dubbing_siliconflow_api_base.value or SILICONFLOW_DEFAULT_BASE)
        )
        self.sfModelEdit.setText(
            str(cfg.dubbing_siliconflow_model.value or SILICONFLOW_MODEL)
        )
        sf_voice = str(
            cfg.dubbing_siliconflow_voice.value or SILICONFLOW_DEFAULT_VOICE
        )
        sf_index = self._find_combo_data(self.sfVoiceCombo, sf_voice)
        if sf_index < 0:
            self.sfVoiceCombo.addItem(f"自定义音色（{sf_voice}）", userData=sf_voice)
            sf_index = self.sfVoiceCombo.count() - 1
        self.sfVoiceCombo.setCurrentIndex(sf_index)

        self.geminiApiKeyEdit.setText(str(cfg.dubbing_gemini_api_key.value or ""))
        self.geminiApiBaseEdit.setText(
            str(cfg.dubbing_gemini_api_base.value or GEMINI_DEFAULT_BASE)
        )
        self.geminiModelEdit.setText(
            str(cfg.dubbing_gemini_model.value or GEMINI_MODEL)
        )
        gemini_voice = str(cfg.dubbing_gemini_voice.value or GEMINI_DEFAULT_VOICE)
        gemini_index = self._find_combo_data(self.geminiVoiceCombo, gemini_voice)
        if gemini_index < 0:
            self.geminiVoiceCombo.addItem(
                f"自定义音色（{gemini_voice}）", userData=gemini_voice
            )
            gemini_index = self.geminiVoiceCombo.count() - 1
        self.geminiVoiceCombo.setCurrentIndex(gemini_index)

        self.openaiApiKeyEdit.setText(str(cfg.dubbing_openai_api_key.value or ""))
        self.openaiApiBaseEdit.setText(
            str(cfg.dubbing_openai_api_base.value or OPENAI_TTS_DEFAULT_BASE)
        )
        self.openaiModelEdit.setText(
            str(cfg.dubbing_openai_model.value or OPENAI_TTS_DEFAULT_MODEL)
        )
        openai_voice = str(
            cfg.dubbing_openai_voice.value or OPENAI_TTS_DEFAULT_VOICE
        ).strip()
        openai_index = self._find_combo_data(self.openaiVoiceCombo, openai_voice)
        if openai_index >= 0:
            self.openaiVoiceCombo.setCurrentIndex(openai_index)
        else:
            self.openaiVoiceCombo.setText(openai_voice)

        self.fitCheck.setChecked(bool(cfg.dubbing_fit_timing.value))
        self.rewriteCheck.setChecked(bool(cfg.dubbing_rewrite_too_long.value))
        self.mixCheck.setChecked(bool(cfg.dubbing_mix_original.value))
        self.duckCheck.setChecked(bool(cfg.dubbing_duck_original.value))
        self.volumeSpin.setValue(int(cfg.dubbing_original_volume.value or 25))
        try:
            speed = float(cfg.dubbing_speed.value or 1.0)
        except (TypeError, ValueError):
            speed = 1.0
        self.speedSpin.setValue(max(0.5, min(2.0, speed)))
        try:
            gain = float(cfg.dubbing_gain.value or 0.0)
        except (TypeError, ValueError):
            gain = 0.0
        self.gainSpin.setValue(max(-10.0, min(10.0, gain)))
        self.stylePromptEdit.setText(str(cfg.dubbing_style_prompt.value or ""))
        self._update_volume_state()

    @staticmethod
    def _find_combo_data(combo: ComboBox, value: str) -> int:
        for index in range(combo.count()):
            if str(combo.itemData(index) or "") == value:
                return index
        return -1

    @staticmethod
    def _editable_combo_value(combo) -> str:
        """可编辑下拉框：选中预设项时取 userData，否则取手输文本。"""
        text = combo.text().strip()
        if not text:
            return ""
        for index in range(combo.count()):
            if combo.itemText(index) == text:
                data = combo.itemData(index)
                if data:
                    return str(data).strip()
        return text

    def _bind_signals(self) -> None:
        self.subtitleBtn.clicked.connect(self._choose_subtitle)
        self.readTxtBtn.clicked.connect(self._choose_text_file)
        self.textOutputBtn.clicked.connect(self._browse_text_output)
        self.videoBtn.clicked.connect(self._choose_video)
        self.indexRefCombo.pathChanged.connect(self._on_ref_audio_edited)
        self.indexRefCombo.browseRequested.connect(self._choose_ref_audio)
        self.sfRefCombo.pathChanged.connect(self._on_sf_ref_audio_edited)
        self.sfRefCombo.browseRequested.connect(self._choose_sf_ref_audio)
        self.indexRefPlayBtn.clicked.connect(
            lambda: self._play_reference_audio(
                self.indexRefCombo.path(), "未选择 IndexTTS 参考音频"
            )
        )
        self.sfRefPlayBtn.clicked.connect(
            lambda: self._play_reference_audio(
                self.sfRefCombo.path(), "未选择 SiliconFlow 参考音频"
            )
        )
        self.indexSavePresetBtn.clicked.connect(
            lambda: self._save_reference_as_preset(
                self.indexRefCombo,
                self.indexRefInfoLabel,
                self.indexRefPlayBtn,
                self.indexSavePresetBtn,
                "未选择参考音频",
            )
        )
        self.sfSavePresetBtn.clicked.connect(
            lambda: self._save_reference_as_preset(
                self.sfRefCombo,
                self.sfRefInfoLabel,
                self.sfRefPlayBtn,
                self.sfSavePresetBtn,
                "未选择参考音频，将使用预设音色",
            )
        )
        self.designVoiceBtn.clicked.connect(self._open_voice_design)
        self.openPresetsBtn.clicked.connect(self._open_presets_dir)
        self.indexDirBtn.clicked.connect(self._choose_index_dir)
        self.previewBtn.clicked.connect(self._on_preview)
        self.startBtn.clicked.connect(self._on_start)
        self.openBtn.clicked.connect(self._open_output_dir)

        self.providerCombo.currentIndexChanged.connect(self._on_provider_changed)
        self.edgeVoiceCombo.currentIndexChanged.connect(self._on_edge_voice_changed)
        self.sfVoiceCombo.currentIndexChanged.connect(self._on_sf_voice_changed)
        self.geminiVoiceCombo.currentIndexChanged.connect(self._on_gemini_voice_changed)
        self.langCombo.currentIndexChanged.connect(self._on_index_lang_changed)
        self.modelCombo.currentIndexChanged.connect(self._on_index_model_changed)
        self.subtitleEdit.editingFinished.connect(self._refresh_speakers)

        self._bind_text_config(self.sfApiKeyEdit, cfg.dubbing_siliconflow_api_key)
        self._bind_text_config(
            self.sfApiBaseEdit,
            cfg.dubbing_siliconflow_api_base,
            SILICONFLOW_DEFAULT_BASE,
        )
        self._bind_text_config(
            self.sfModelEdit, cfg.dubbing_siliconflow_model, SILICONFLOW_MODEL
        )
        self._bind_text_config(self.geminiApiKeyEdit, cfg.dubbing_gemini_api_key)
        self._bind_text_config(
            self.geminiApiBaseEdit,
            cfg.dubbing_gemini_api_base,
            GEMINI_DEFAULT_BASE,
        )
        self._bind_text_config(
            self.geminiModelEdit, cfg.dubbing_gemini_model, GEMINI_MODEL
        )
        self._bind_text_config(self.openaiApiKeyEdit, cfg.dubbing_openai_api_key)
        self._bind_text_config(
            self.openaiApiBaseEdit,
            cfg.dubbing_openai_api_base,
            OPENAI_TTS_DEFAULT_BASE,
        )
        self._bind_text_config(
            self.openaiModelEdit,
            cfg.dubbing_openai_model,
            OPENAI_TTS_DEFAULT_MODEL,
        )
        self.openaiVoiceCombo.currentTextChanged.connect(
            self._on_openai_voice_changed
        )
        self._bind_text_config(self.stylePromptEdit, cfg.dubbing_style_prompt)

        self.fitCheck.toggled.connect(
            lambda checked: cfg.set(cfg.dubbing_fit_timing, bool(checked))
        )
        self.rewriteCheck.toggled.connect(
            lambda checked: cfg.set(cfg.dubbing_rewrite_too_long, bool(checked))
        )
        self.mixCheck.toggled.connect(self._on_mix_changed)
        self.duckCheck.toggled.connect(
            lambda checked: cfg.set(cfg.dubbing_duck_original, bool(checked))
        )
        self.volumeSpin.valueChanged.connect(
            lambda value: cfg.set(cfg.dubbing_original_volume, int(value))
        )
        self.speedSpin.valueChanged.connect(
            lambda value: cfg.set(cfg.dubbing_speed, round(float(value), 2))
        )
        self.gainSpin.valueChanged.connect(
            lambda value: cfg.set(cfg.dubbing_gain, round(float(value), 1))
        )

        for signal in (
            self.fitCheck.toggled,
            self.rewriteCheck.toggled,
            self.mixCheck.toggled,
            self.duckCheck.toggled,
            self.volumeSpin.valueChanged,
            self.speedSpin.valueChanged,
            self.gainSpin.valueChanged,
        ):
            signal.connect(lambda *_: self._update_options_summary())

    # ------------------------------------------------------------- actions
    def _bind_text_config(self, edit, config_item, default: str = "") -> None:
        def _save() -> None:
            value = edit.text().strip()
            cfg.set(config_item, value or default)

        edit.editingFinished.connect(_save)

    def _provider(self) -> str:
        index = self.providerCombo.currentIndex()
        if 0 <= index < len(_PROVIDER_VALUES):
            return _PROVIDER_VALUES[index]
        return "edge"

    def _selected_edge_voice(self) -> str:
        return str(self.edgeVoiceCombo.currentData() or EDGE_VOICES[0][1])

    def _selected_sf_voice(self) -> str:
        return str(self.sfVoiceCombo.currentData() or SILICONFLOW_DEFAULT_VOICE)

    def _selected_gemini_voice(self) -> str:
        return str(self.geminiVoiceCombo.currentData() or GEMINI_DEFAULT_VOICE)

    def _selected_openai_voice(self) -> str:
        return (
            self._editable_combo_value(self.openaiVoiceCombo)
            or OPENAI_TTS_DEFAULT_VOICE
        )

    def _apply_provider_visibility(self) -> None:
        provider = self._provider()
        self.edgePanel.setVisible(provider == "edge")
        self.indexPanel.setVisible(provider == "index_tts")
        self.siliconflowPanel.setVisible(provider == "siliconflow")
        self.geminiPanel.setVisible(provider == "gemini")
        self.openaiPanel.setVisible(provider == "openai")
        self.providerHint.setText(_PROVIDER_HINTS.get(provider, ""))
        self._apply_option_visibility()
        self._refresh_speakers()

    def _apply_option_visibility(self) -> None:
        """文本朗读隐藏时间轴、混音和改写等只与字幕/视频相关的选项。"""
        is_subtitle = self._input_mode == "subtitle"
        self.fitCheck.setVisible(is_subtitle)
        self.rewriteCheck.setVisible(is_subtitle)
        self.mixCheck.setVisible(is_subtitle)
        self.volumeWidget.setVisible(is_subtitle)
        self.duckCheck.setVisible(is_subtitle)
        self.styleWidget.setVisible(self._provider() in ("siliconflow", "gemini"))
        self._update_options_summary()

    def _apply_model_visibility(self) -> None:
        """IndexTTS 2.5 可选 5 种语言；2.0 固定中英文，语言下拉显示但不可选。"""
        version = self._current_model_value()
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
        if is_v25:
            self.indexHint.setText(
                "IndexTTS 2.5 支持中文、英文、日语、西班牙语和阿拉伯语；首次加载模型约 1～3 分钟。"
            )
        else:
            self.indexHint.setText(
                "IndexTTS 2.0 仅支持中文和英文；首次加载模型约 1～3 分钟。"
            )

    def _on_provider_changed(self, _index: int) -> None:
        cfg.set(cfg.dubbing_provider, self._provider())
        self._apply_provider_visibility()

    def _on_edge_voice_changed(self, _index: int) -> None:
        cfg.set(cfg.dubbing_edge_voice, self._selected_edge_voice())

    def _on_sf_voice_changed(self, _index: int) -> None:
        cfg.set(cfg.dubbing_siliconflow_voice, self._selected_sf_voice())

    def _on_gemini_voice_changed(self, _index: int) -> None:
        cfg.set(cfg.dubbing_gemini_voice, self._selected_gemini_voice())

    def _on_openai_voice_changed(self, _text: str = "") -> None:
        cfg.set(cfg.dubbing_openai_voice, self._selected_openai_voice())

    def _on_index_lang_changed(self, index: int) -> None:
        if 0 <= index < len(_LANG_VALUES):
            cfg.set(cfg.dubbing_index_tts_lang, _LANG_VALUES[index])

    def _on_index_model_changed(self, index: int) -> None:
        if 0 <= index < len(_MODEL_VALUES):
            cfg.set(cfg.dubbing_index_tts_model, _MODEL_VALUES[index])
        self._apply_model_visibility()

    def _on_ref_audio_edited(self, _path: str = "") -> None:
        # 参考音频只在本次会话使用，不写入持久配置，保证下次启动默认清空
        self._update_ref_audio_info(
            self.indexRefCombo,
            self.indexRefInfoLabel,
            self.indexRefPlayBtn,
            self.indexSavePresetBtn,
        )

    def _on_sf_ref_audio_edited(self, _path: str = "") -> None:
        if not self.sfRefCombo.path().strip():
            self.sfCloneTextEdit.clear()
        self._update_ref_audio_info(
            self.sfRefCombo,
            self.sfRefInfoLabel,
            self.sfRefPlayBtn,
            self.sfSavePresetBtn,
            empty_text="未选择参考音频，将使用预设音色",
        )

    def _on_mix_changed(self, checked: bool) -> None:
        cfg.set(cfg.dubbing_mix_original, bool(checked))
        self._update_volume_state()

    def _update_volume_state(self) -> None:
        enabled = self.mixCheck.isChecked()
        self.volumeSpin.setEnabled(enabled)
        self.duckCheck.setEnabled(enabled)

    def _update_options_summary(self) -> None:
        if not hasattr(self, "optionsCard"):
            return
        if self._input_mode == "text":
            self.optionsCard.set_summary(
                f"语速 {self.speedSpin.value():.2f}× · 文本朗读"
            )
            return
        if self.mixCheck.isChecked():
            mode = "原声闪避" if self.duckCheck.isChecked() else "混入原声"
        else:
            mode = "替换原声"
        self.optionsCard.set_summary(
            f"语速 {self.speedSpin.value():.2f}× · {mode}"
        )

    def _update_ref_audio_info(
        self,
        picker: VoicePresetCombo,
        label: CaptionLabel,
        play_button: PushButton,
        save_button: PushButton | None = None,
        empty_text: str = "未选择参考音频",
    ) -> None:
        path = picker.path().strip()
        if not path:
            label.setText(empty_text)
            play_button.setEnabled(False)
            if save_button is not None:
                save_button.setEnabled(False)
            return
        if not Path(path).is_file():
            label.setText("参考音频不存在")
            play_button.setEnabled(False)
            if save_button is not None:
                save_button.setEnabled(False)
            return
        try:
            duration_ms = probe_audio_duration_ms(path)
        except Exception as exc:  # noqa: BLE001
            label.setText(f"无法读取参考音频：{exc}")
            play_button.setEnabled(False)
            if save_button is not None:
                save_button.setEnabled(False)
            return
        seconds = duration_ms / 1000.0
        if seconds < 5.0:
            timing = "偏短（建议 5～15 秒）"
        elif seconds > 15.0:
            timing = "偏长（建议 5～15 秒）"
        else:
            timing = "适合克隆"
        preset = is_voice_preset_path(path)
        prefix = "" if preset else f"{Path(path).name} · "
        label.setText(f"{prefix}{seconds:.1f} 秒 · {timing}")
        play_button.setEnabled(True)
        if save_button is not None:
            if preset:
                save_button.setEnabled(False)
                save_button.setToolTip("当前已经是预设音色")
            else:
                save_button.setEnabled(True)
                save_button.setToolTip("把当前参考音频复制到程序目录的 voice_presets 文件夹")

    def _save_reference_as_preset(
        self,
        picker: VoicePresetCombo,
        label: CaptionLabel,
        play_button: PushButton,
        save_button: PushButton,
        empty_text: str,
    ) -> None:
        path = picker.path().strip()
        if not path or not Path(path).is_file():
            self._warn("请先选择有效的参考音频")
            return
        if is_voice_preset_path(path):
            self._warn("当前音频已经在预设音色目录中")
            return
        default_name = Path(path).stem
        name, ok = QInputDialog.getText(
            self, "保存为预设音色", "预设音色名称：", text=default_name
        )
        if not ok or not name.strip():
            return
        try:
            try:
                saved = save_voice_preset(path, name)
            except FileExistsError as exc:
                answer = QMessageBox.question(
                    self,
                    "覆盖预设",
                    f"预设已存在：{Path(str(exc)).name}\n是否覆盖？",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    return
                saved = save_voice_preset(path, name, overwrite=True)
        except Exception as exc:  # noqa: BLE001
            self._warn(f"保存预设失败：{exc}")
            return
        picker.refresh_presets(keep_path=False)
        picker.set_path(str(saved), emit=False)
        self._update_ref_audio_info(
            picker, label, play_button, save_button, empty_text=empty_text
        )
        self.statusLabel.setText(f"已保存预设音色：{saved.name}")
        InfoBar.success(
            title="已保存为预设",
            content=f"预设音色：{saved.name}",
            duration=3000,
            position=InfoBarPosition.TOP,
            parent=self,
        )

    def _open_presets_dir(self) -> None:
        try:
            folder = get_voice_presets_dir(ensure=True)
            open_folder(str(folder))
        except Exception as exc:  # noqa: BLE001
            self._warn(f"无法打开预设音色目录：{exc}")

    def _open_voice_design(self) -> None:
        dialog = VoiceDesignDialog(self)
        dialog.presetSaved.connect(self._on_voice_design_saved)
        dialog.exec_()

    def _on_voice_design_saved(self, path: str) -> None:
        self.indexRefCombo.refresh_presets(keep_path=True)
        self.sfRefCombo.refresh_presets(keep_path=True)
        provider = self._provider()
        if provider == "siliconflow":
            self.sfRefCombo.set_path(path, emit=False)
            self._update_ref_audio_info(
                self.sfRefCombo,
                self.sfRefInfoLabel,
                self.sfRefPlayBtn,
                self.sfSavePresetBtn,
                empty_text="未选择参考音频，将使用预设音色",
            )
        elif provider == "index_tts":
            self.indexRefCombo.set_path(path, emit=False)
            self._update_ref_audio_info(
                self.indexRefCombo,
                self.indexRefInfoLabel,
                self.indexRefPlayBtn,
                self.indexSavePresetBtn,
            )
        else:
            # 当前提供商不使用参考音频，只刷新预设下拉，切换后再手动选择
            self.statusLabel.setText(
                f"已保存预设音色：{Path(path).name}（切换到 IndexTTS / SiliconFlow 后可在参考音频下拉中选择）"
            )
            return
        self.statusLabel.setText(f"已保存预设音色：{Path(path).name}")

    def _play_reference_audio(self, path: str, empty_message: str) -> None:
        if not path:
            self._warn(empty_message)
            return
        if not Path(path).is_file():
            self._warn(f"参考音频不存在：{path}")
            return
        try:
            self._player.stop()
            self._player.setMedia(QMediaContent(QUrl.fromLocalFile(path)))
            self._player.setVolume(80)
            self._player.play()
            self.statusLabel.setText("正在试听参考音频")
        except Exception as exc:  # noqa: BLE001
            self._warn(f"无法播放参考音频：{exc}")

    # ------------------------------------------------------------------ 多说话人
    def _load_all_speaker_data(self) -> dict:
        raw = str(cfg.dubbing_speaker_profiles.value or "{}").strip()
        try:
            data = json.loads(raw) if raw else {}
        except Exception:
            data = {}
        if not isinstance(data, dict):
            return {}
        if any(key in _PROVIDER_VALUES for key in data.keys()):
            return data
        if data:
            return {self._provider(): data}
        return {}

    def _on_subtitle_edited(self) -> None:
        self._refresh_speakers()

    def _clear_speaker_rows(self) -> None:
        while self.speakersRowsLayout.count():
            item = self.speakersRowsLayout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._speaker_rows = []

    def _refresh_speakers(self) -> None:
        if not hasattr(self, "speakersRowsLayout"):
            return
        self._clear_speaker_rows()
        if self._input_mode != "subtitle":
            self.speakersHint.setText("")
            self.speakersCard.setVisible(False)
            return
        subtitle = self.subtitleEdit.text().strip()
        if not subtitle or not Path(subtitle).is_file():
            self.speakersHint.setText("")
            self.speakersCard.setVisible(False)
            return
        try:
            stat = Path(subtitle).stat()
            cache_key = (subtitle, stat.st_mtime_ns, stat.st_size)
        except OSError as exc:
            cache_key = None
            parse_error: Exception | None = exc
        else:
            parse_error = None
        names: list[str] | None = None
        if cache_key is not None and self._speaker_parse_cache is not None:
            if self._speaker_parse_cache[0] == cache_key:
                names = list(self._speaker_parse_cache[1])
        if names is None:
            try:
                segments = load_dubbing_segments(subtitle)
            except Exception as exc:  # noqa: BLE001
                parse_error = exc
            else:
                names = []
                for segment in segments:
                    if segment.speaker not in names:
                        names.append(segment.speaker)
                if cache_key is not None:
                    self._speaker_parse_cache = (cache_key, list(names))
        if names is None:
            self.speakersCard.setVisible(True)
            self.speakersCard.set_summary("字幕解析失败")
            self.speakersHint.setText(f"无法解析字幕中的说话人标签：{parse_error}")
            return
        named = [name for name in names if name != "default"]
        if not named:
            self.speakersHint.setText("")
            self.speakersCard.setVisible(False)
            return
        # 默认说话人排最后，方便先配置具名角色
        ordered = named + (["default"] if "default" in names else [])
        self.speakersCard.setVisible(True)
        self.speakersCard.set_summary(f"检测到 {len(named)} 个说话人")
        self.speakersHint.setText(
            "每个角色可单独指定音色/参考音频；留空沿用上方默认音色。"
            "字幕标签支持 [Alice] 台词、Alice: 台词、【小明】台词。"
        )
        provider = self._provider()
        saved = parse_speaker_profiles(
            str(cfg.dubbing_speaker_profiles.value or "{}"), provider
        )
        for name in ordered:
            row_widget = QWidget(self.speakersContainer)
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(8)
            display_name = "未标注（默认）" if name == "default" else name
            name_label = BodyLabel(display_name, row_widget)
            name_label.setMinimumWidth(110)
            row_layout.addWidget(name_label)
            profile = saved.get(name)
            row = {"name": name, "kind": provider}
            if provider == "index_tts":
                picker = VoicePresetCombo(
                    row_widget, empty_label="沿用上方默认参考音频"
                )
                # 多说话人参考音频与上方默认参考音频一样，只在本次会话使用，启动默认清空
                picker.pathChanged.connect(self._save_speaker_profiles)
                picker.browseRequested.connect(
                    lambda picker=picker: self._choose_speaker_audio(picker)
                )
                row_layout.addWidget(picker, 1)
                row["picker"] = picker
            elif provider == "openai":
                combo = EditableComboBox(row_widget)
                combo.setPlaceholderText("沿用默认音色（可输入自定义音色）")
                for label, voice in OPENAI_TTS_VOICES:
                    combo.addItem(label, userData=voice)
                if profile and profile.voice:
                    index = self._find_combo_data(combo, profile.voice)
                    if index >= 0:
                        combo.setCurrentIndex(index)
                    else:
                        combo.setText(profile.voice)
                combo.currentTextChanged.connect(self._save_speaker_profiles)
                row_layout.addWidget(combo, 1)
                row["combo"] = combo
                row["editable"] = True
            else:
                combo = ComboBox(row_widget)
                combo.addItem("沿用默认音色", userData="")
                choices = {
                    "edge": EDGE_VOICES,
                    "siliconflow": SILICONFLOW_VOICES,
                    "gemini": GEMINI_VOICES,
                }[provider]
                for label, voice in choices:
                    combo.addItem(label, userData=voice)
                if profile and profile.voice:
                    index = self._find_combo_data(combo, profile.voice)
                    if index < 0:
                        combo.addItem(f"自定义（{profile.voice}）", userData=profile.voice)
                        index = combo.count() - 1
                    combo.setCurrentIndex(index)
                combo.currentIndexChanged.connect(self._save_speaker_profiles)
                row_layout.addWidget(combo, 1)
                row["combo"] = combo
            self.speakersRowsLayout.addWidget(row_widget)
            self._speaker_rows.append(row)

    def _choose_speaker_audio(self, picker: VoicePresetCombo) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择该说话人的参考音频", "", _AUDIO_FILTER
        )
        if path:
            picker.set_path(path, emit=False)

    def _collect_speaker_profiles(self) -> dict[str, SpeakerProfile]:
        if self._input_mode != "subtitle":
            return {}
        profiles: dict[str, SpeakerProfile] = {}
        for row in self._speaker_rows:
            name = row["name"]
            if row["kind"] == "index_tts":
                path = row["picker"].path().strip()
                if path:
                    profiles[name] = SpeakerProfile(name=name, clone_audio_path=path)
            else:
                if row.get("editable"):
                    voice = self._editable_combo_value(row["combo"])
                else:
                    voice = str(row["combo"].currentData() or "").strip()
                if voice:
                    profiles[name] = SpeakerProfile(name=name, voice=voice)
        return profiles

    def _save_speaker_profiles(self, *_args) -> None:
        if not hasattr(self, "_speaker_rows") or not self._speaker_rows:
            return
        all_data = self._load_all_speaker_data()
        provider = self._provider()
        existing = all_data.get(provider)
        if not isinstance(existing, dict):
            existing = {}
        current = {
            name: dict(values)
            for name, values in existing.items()
            if isinstance(values, dict)
        }
        # 参考音频/参考原文不落盘（仅本次会话有效），顺便清理旧配置里残留的克隆字段
        for entry in current.values():
            for stale_key in ("clone_audio_path", "clone_audio", "clone_audio_text"):
                entry.pop(stale_key, None)
        for row in self._speaker_rows:
            name = row["name"]
            entry = dict(current.get(name, {}))
            if row["kind"] == "index_tts":
                # 不持久化 IndexTTS 多说话人参考音频路径
                entry.pop("clone_audio_path", None)
                entry.pop("clone_audio", None)
                entry.pop("clone_audio_text", None)
            else:
                if row.get("editable"):
                    voice = self._editable_combo_value(row["combo"])
                else:
                    voice = str(row["combo"].currentData() or "").strip()
                if voice:
                    entry["voice"] = voice
                else:
                    entry.pop("voice", None)
            if entry:
                current[name] = entry
            else:
                current.pop(name, None)
        all_data[provider] = current
        cfg.set(
            cfg.dubbing_speaker_profiles,
            json.dumps(all_data, ensure_ascii=False),
        )

    # ------------------------------------------------------------------ drag & drop
    def dragEnterEvent(self, event) -> None:
        files = _dropped_local_files(event)
        supported = _TEXT_EXTS
        if self._provider() in ("index_tts", "siliconflow"):
            supported |= _AUDIO_EXTS
        if self._input_mode == "subtitle":
            supported |= _SUBTITLE_EXTS | _VIDEO_EXTS
        if any(path.suffix.lower() in supported for path in files):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        files = _dropped_local_files(event)
        got_subtitle = got_video = got_audio = got_text = False
        text_path: Path | None = None
        provider = self._provider()
        for path in files:
            suffix = path.suffix.lower()
            if suffix in _TEXT_EXTS and not got_text:
                got_text = True
                text_path = path
            elif suffix in _SUBTITLE_EXTS and not got_subtitle:
                if self._input_mode != "subtitle":
                    continue
                self.subtitleEdit.setText(str(path))
                got_subtitle = True
            elif suffix in _VIDEO_EXTS and not got_video:
                if self._input_mode != "subtitle":
                    continue
                self.videoEdit.setText(str(path))
                got_video = True
            elif suffix in _AUDIO_EXTS and not got_audio:
                if provider == "siliconflow":
                    self.sfRefCombo.set_path(str(path), emit=False)
                    got_audio = True
                elif provider == "index_tts":
                    self.indexRefCombo.set_path(str(path), emit=False)
                    got_audio = True
        if got_text and text_path is not None:
            self._load_text_file(text_path)
        if got_audio:
            if provider == "siliconflow":
                self._on_sf_ref_audio_edited()
            else:
                self._on_ref_audio_edited()
        if got_subtitle:
            self._refresh_speakers()
        if got_text or got_subtitle or got_video or got_audio:
            event.acceptProposedAction()
        else:
            event.ignore()

    def _choose_subtitle(self) -> None:
        formats = " ".join(f"*.{fmt.value}" for fmt in SupportedSubtitleFormats)
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择字幕或文本文件",
            "",
            f"支持的字幕或文本 ({formats} *.txt);;文本文件 (*.txt);;字幕文件 ({formats})",
        )
        if not path:
            return
        if Path(path).suffix.lower() in _TEXT_EXTS:
            self._load_text_file(Path(path))
            return
        self.subtitleEdit.setText(path)
        self._refresh_speakers()

    def _choose_text_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "读取文本文件", "", "文本文件 (*.txt);;所有文件 (*)"
        )
        if path:
            self._load_text_file(Path(path))

    def _load_text_file(self, path: Path) -> bool:
        try:
            content = _read_text_with_fallback(path)
        except OSError as exc:
            self._warn(f"读取文本文件失败：{exc}")
            return False
        if not content.strip():
            self._warn("文本文件是空的")
            return False
        self._set_input_mode("text")
        self.textInput.setPlainText(content)
        self.textOutputEdit.setText(str(path.with_name(f"{path.stem}.tts.wav")))
        self.statusLabel.setText(f"已读取文本：{path.name}")
        return True

    def _desktop_dir(self) -> Path:
        desktop = QStandardPaths.writableLocation(QStandardPaths.DesktopLocation)
        return Path(desktop) if desktop else Path.home()

    def _default_text_output_path(self) -> Path:
        base = self._desktop_dir()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        candidate = base / f"文本朗读_{stamp}.wav"
        counter = 1
        while candidate.exists():
            candidate = base / f"文本朗读_{stamp}_{counter}.wav"
            counter += 1
        return candidate

    def _text_output_path(self) -> Path:
        raw = self.textOutputEdit.text().strip()
        path = Path(raw).expanduser() if raw else self._default_text_output_path()
        if path.suffix.lower() != ".wav":
            path = path.with_suffix(".wav")
        return path

    def _browse_text_output(self) -> None:
        current = self.textOutputEdit.text().strip()
        if not current:
            current = str(self._default_text_output_path())
        path, _ = QFileDialog.getSaveFileName(
            self, "选择朗读音频保存位置", current, "WAV 音频 (*.wav)"
        )
        if path:
            out = Path(path)
            if out.suffix.lower() != ".wav":
                out = out.with_suffix(".wav")
            self.textOutputEdit.setText(str(out))

    def _set_input_mode(self, mode: str) -> None:
        if mode not in ("subtitle", "text"):
            return
        self._input_mode = mode
        route = "text_mode" if mode == "text" else "subtitle_mode"
        if hasattr(self, "modePivot"):
            self.modePivot.setCurrentItem(route)
        is_text = mode == "text"
        self.filesCard.setVisible(not is_text)
        self.textCard.setVisible(is_text)
        self.subtitleLabel.setText(
            "直接粘贴文本或读取 TXT，整段原样交给所选引擎生成一条音频，不处理视频"
            if is_text
            else "根据字幕生成配音音轨，可选合入视频；也可以直接粘贴文本朗读"
        )
        self.startBtn.setText("生成音频" if is_text else "开始配音")
        self._apply_option_visibility()
        if not is_text:
            self._refresh_speakers()
        elif hasattr(self, "speakersCard"):
            self._clear_speaker_rows()
            self.speakersCard.setVisible(False)

    def _choose_video(self) -> None:
        formats = " ".join(f"*.{fmt.value}" for fmt in SupportedVideoFormats)
        path, _ = QFileDialog.getOpenFileName(
            self, "选择视频文件", "", f"视频文件 ({formats})"
        )
        if path:
            self.videoEdit.setText(path)

    def _choose_ref_audio(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 IndexTTS 参考音频", "", _AUDIO_FILTER
        )
        if path:
            self.indexRefCombo.set_path(path, emit=False)
            self._on_ref_audio_edited()

    def _choose_sf_ref_audio(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 SiliconFlow 参考音频", "", _AUDIO_FILTER
        )
        if path:
            self.sfRefCombo.set_path(path, emit=False)
            self._on_sf_ref_audio_edited()

    def _choose_index_dir(self) -> None:
        current = (
            str(cfg.dubbing_index_tts_dir.value or "").strip()
            or str(resolve_index_tts_home())
        )
        path = QFileDialog.getExistingDirectory(self, "选择 Index-TTS 项目目录", current)
        if path:
            cfg.set(cfg.dubbing_index_tts_dir, path)
            self.indexDirBtn.setToolTip(f"当前 IndexTTS 目录：{path}\n点击选择其他目录")

    # ----------------------------------------------------------- validation
    def _validate_index_ready(self) -> bool:
        ref = self.indexRefCombo.path().strip()
        if not ref:
            self._warn("请选择 IndexTTS 参考音频")
            return False
        if not Path(ref).is_file():
            self._warn(f"参考音频不存在：{ref}")
            return False
        if self._input_mode == "subtitle":
            for row in self._speaker_rows:
                if row["kind"] == "index_tts":
                    path = row["picker"].path().strip()
                    if path and not Path(path).is_file():
                        self._warn(f"说话人 {row['name']} 的参考音频不存在：{path}")
                        return False
        home = str(cfg.dubbing_index_tts_dir.value or "").strip()
        version = self._current_model_value()
        missing = index_tts_ready(home, version)
        if missing:
            self._warn(missing)
            return False
        return True

    def _validate_dub_config(self, dub_cfg) -> bool:
        provider = dub_cfg.provider
        if provider == "index_tts":
            if not self._validate_index_ready():
                return False
        elif provider == "siliconflow":
            if not dub_cfg.api_key:
                self._warn("请填写 SiliconFlow API Key")
                return False
            for name, profile in dub_cfg.speaker_profiles.items():
                if profile.clone_audio_path and not Path(profile.clone_audio_path).is_file():
                    self._warn(
                        f"说话人 {name} 的参考音频不存在：{profile.clone_audio_path}"
                    )
                    return False
        elif provider == "gemini":
            if not dub_cfg.api_key:
                self._warn("请填写 Gemini API Key")
                return False
        elif provider == "openai":
            if not str(dub_cfg.base_url or "").startswith(("http://", "https://")):
                self._warn("请填写有效的接口地址（需以 http:// 或 https:// 开头）")
                return False
            if not dub_cfg.voice:
                self._warn("请选择或填写音色")
                return False
            if not dub_cfg.model:
                self._warn("请填写模型名称")
                return False
        return True

    # -------------------------------------------------------------- build cfg
    def _build_run_config(self):
        provider = self._provider()
        kwargs = {
            "provider": provider,
            "speed": round(float(self.speedSpin.value()), 2),
            "gain": round(float(self.gainSpin.value()), 1),
            "style_prompt": self.stylePromptEdit.text().strip(),
            "speaker_profiles": self._collect_speaker_profiles(),
        }
        if provider == "edge":
            kwargs["voice"] = self._selected_edge_voice()
        elif provider == "index_tts":
            ref = self.indexRefCombo.path().strip()
            kwargs["voice"] = ref
            kwargs["ref_audio"] = ref
        elif provider == "siliconflow":
            kwargs["voice"] = self._selected_sf_voice()
            kwargs["ref_audio"] = self.sfRefCombo.path().strip()
            kwargs["clone_text"] = self.sfCloneTextEdit.text().strip()
            kwargs["api_key"] = self.sfApiKeyEdit.text().strip()
            kwargs["api_base"] = (
                self.sfApiBaseEdit.text().strip() or SILICONFLOW_DEFAULT_BASE
            )
            kwargs["model"] = self.sfModelEdit.text().strip() or SILICONFLOW_MODEL
        elif provider == "gemini":
            kwargs["voice"] = self._selected_gemini_voice()
            kwargs["api_key"] = self.geminiApiKeyEdit.text().strip()
            kwargs["api_base"] = (
                self.geminiApiBaseEdit.text().strip() or GEMINI_DEFAULT_BASE
            )
            kwargs["model"] = self.geminiModelEdit.text().strip() or GEMINI_MODEL
        elif provider == "openai":
            kwargs["voice"] = self._selected_openai_voice()
            kwargs["api_key"] = self.openaiApiKeyEdit.text().strip() or None
            kwargs["api_base"] = (
                self.openaiApiBaseEdit.text().strip() or OPENAI_TTS_DEFAULT_BASE
            )
            kwargs["model"] = (
                self.openaiModelEdit.text().strip() or OPENAI_TTS_DEFAULT_MODEL
            )
        return build_dubbing_config(cfg, **kwargs)

    def _make_speech_provider_config(
        self,
    ) -> tuple[SpeechProviderConfig, object, str, str | None, str | None]:
        dub_cfg = self._build_run_config()
        response_format = (
            "wav"
            if dub_cfg.provider in ("index_tts", "gemini")
            else "mp3"
        )
        if dub_cfg.provider == "siliconflow":
            response_format = str(dub_cfg.response_format or "mp3")
        speech_cfg = SpeechProviderConfig(
            provider=dub_cfg.provider,
            voice=dub_cfg.voice,
            response_format=response_format,
            sample_rate=dub_cfg.sample_rate,
            speed=dub_cfg.speed,
            gain=dub_cfg.gain,
            timeout=dub_cfg.timeout,
            style_prompt=dub_cfg.style_prompt,
            api_key=dub_cfg.api_key,
            base_url=dub_cfg.base_url,
            model=dub_cfg.model,
            index_tts_home=dub_cfg.index_tts_home,
            index_tts_model_version=dub_cfg.index_tts_model_version,
            index_tts_language=dub_cfg.index_tts_language,
            index_tts_device=dub_cfg.index_tts_device,
        )
        clone_audio = None
        clone_text = None
        if dub_cfg.provider == "index_tts":
            clone_audio = dub_cfg.voice or None
        elif dub_cfg.provider == "siliconflow":
            default_profile = dub_cfg.speaker_profiles.get("default")
            if default_profile and default_profile.clone_audio_path:
                clone_audio = default_profile.clone_audio_path
                clone_text = default_profile.clone_audio_text
        return speech_cfg, dub_cfg, dub_cfg.voice, clone_audio, clone_text

    def _on_preview(self) -> None:
        if self._preview_thread and self._preview_thread.isRunning():
            return
        text = self.trialEdit.text().strip()
        if not text:
            self._warn("请输入试听文案")
            return
        try:
            speech_cfg, dub_cfg, voice, clone_audio, clone_text = (
                self._make_speech_provider_config()
            )
        except ValueError as exc:
            self._warn(str(exc))
            return
        if not self._validate_dub_config(dub_cfg):
            return

        if self._last_preview_path:
            try:
                shutil.rmtree(Path(self._last_preview_path).parent, ignore_errors=True)
            except Exception:
                pass
            self._last_preview_path = None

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
            speech_cfg,
            text,
            voice=voice,
            clone_audio_path=clone_audio,
            clone_audio_text=clone_text,
            style_prompt=speech_cfg.style_prompt,
            parent=self,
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
        self.modePivot.setEnabled(not busy)
        self.readTxtBtn.setEnabled(not busy)
        self.textOutputBtn.setEnabled(not busy)
        self.textInput.setEnabled(not busy)
        self.textOutputEdit.setEnabled(not busy)
        self.providerCombo.setEnabled(not busy)
        self.edgeVoiceCombo.setEnabled(not busy)
        self.sfVoiceCombo.setEnabled(not busy)
        self.geminiVoiceCombo.setEnabled(not busy)
        self.indexDirBtn.setEnabled(not busy)
        self.designVoiceBtn.setEnabled(not busy)
        self.openPresetsBtn.setEnabled(not busy)

    def _on_start(self) -> None:
        if self._preview_thread and self._preview_thread.isRunning():
            self._warn("正在生成试听，请稍候再开始")
            return
        is_text = self._input_mode == "text"
        text = ""
        if is_text:
            text = self.textInput.toPlainText().strip()
            if not text:
                self._warn("请粘贴要朗读的文本，或读取一个 TXT 文件")
                return
        else:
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
        try:
            dub_cfg = self._build_run_config()
        except ValueError as exc:
            self._warn(str(exc))
            return
        if not self._validate_dub_config(dub_cfg):
            return

        if is_text:
            audio_out = self._text_output_path()
            self.textOutputEdit.setText(str(audio_out))
            self._last_output_dir = str(audio_out.parent)
            task = DubbingTask(
                subtitle_path="",
                video_path=None,
                audio_output_path=str(audio_out),
                video_output_path=None,
                config=dub_cfg,
                text_content=text,
                result=None,
            )
            start_status = "开始生成朗读音频"
        else:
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
            start_status = "开始配音"
        self.progressBar.setValue(0)
        self.statusLabel.setText(start_status)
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
        is_text = task.text_content is not None
        self.statusLabel.setText("朗读音频已生成" if is_text else "配音完成")
        result = task.result
        if result:
            self._last_output_dir = str(result.audio_path.parent)
            if is_text:
                self.statusLabel.setText(f"朗读音频已生成：{result.audio_path.name}")
        content = (
            "朗读音频已生成，已保存到输出目录"
            if is_text
            else "配音已完成，已保存到输出目录"
        )
        if result and result.video_path:
            content = "配音音轨和配音视频已生成"
        if result and result.warnings:
            content += f"（{len(result.warnings)} 条时长处理提示）"
        InfoBar.success(
            title="生成完成" if is_text else "配音完成",
            content=content,
            duration=4000,
            position=InfoBarPosition.TOP,
            parent=self,
        )

    def _on_dubbing_error(self, message: str) -> None:
        self._set_busy(False)
        self.progressBar.setValue(0)
        is_text = self._input_mode == "text"
        self.statusLabel.setText("朗读失败" if is_text else "配音失败")
        InfoBar.error(
            title="生成失败" if is_text else "配音失败",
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
        text_output = self.textOutputEdit.text().strip()
        candidates = [video, subtitle]
        if text_output:
            candidates.append(text_output)
        for candidate in candidates:
            if candidate and Path(candidate).expanduser().is_file():
                open_folder(str(Path(candidate).expanduser().parent))
                return
        if self._input_mode == "text":
            open_folder(str(self._desktop_dir()))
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
