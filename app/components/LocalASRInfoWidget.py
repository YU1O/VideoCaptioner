# coding=utf-8
"""本地引擎（Qwen3-ASR / MOSS-Transcribe）的设置页。

排布和说明文字尽量与 FasterWhisperSettingWidget 保持一致：
主设置组放模型、对齐模型、运行设备、源语言；
VAD 设置组放 VAD 过滤、阈值、方法；其他设置组放人声分离、单字时间戳、提示词。
模型选择支持自动扫描各自 models 目录，并保留“选择文件夹”指定外部目录。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QCompleter, QFileDialog, QVBoxLayout, QWidget
from qfluentwidgets import (
    ComboBoxSettingCard,
    EditableComboBox,
    InfoBar,
    PushButton,
    SettingCard,
    SettingCardGroup,
    SingleDirectionScrollArea,
    SwitchSettingCard,
)
from qfluentwidgets import FluentIcon as FIF
from qfluentwidgets.common.config import ConfigItem, qconfig

from ..common.config import cfg
from ..common.local_paths import resolve_moss_asr_home, resolve_qwen3_asr_home
from ..core.entities import (
    LOCAL_VAD_METHODS,
    TranscribeLanguageEnum,
    TranscribeModelEnum,
)
from ..core.utils.platform_utils import open_folder
from .LineEditSettingCard import LineEditSettingCard
from .SpinBoxSettingCard import DoubleSpinBoxSettingCard


QWEN_MODELS_ROOT = resolve_qwen3_asr_home() / "models"
MOSS_MODELS_ROOT = resolve_moss_asr_home() / "models"


def _norm_path(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(os.path.expanduser(str(path))))


def _read_model_kind(folder: Path) -> str:
    """读取 config.json 判断模型类型，用于过滤下拉候选。"""
    config_path = folder / "config.json"
    if not config_path.is_file():
        return ""
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    thinker = data.get("thinker_config") if isinstance(data.get("thinker_config"), dict) else {}
    model_type = str(thinker.get("model_type") or data.get("model_type") or "").lower()
    architectures = data.get("architectures") or thinker.get("architectures") or []
    if model_type == "qwen3_forced_aligner":
        return "forced_aligner"
    if model_type == "qwen3_asr":
        return "qwen_asr"
    if model_type == "moss_transcribe_diarize" or any(
        "MossTranscribeDiarize" in str(name) for name in architectures
    ):
        return "moss"
    return ""


class SearchableModelComboBox(EditableComboBox):
    """可输入搜索的模型下拉框，未匹配到候选项时恢复为当前有效选择。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._last_valid_index = -1
        self.editingFinished.connect(self._restore_valid_selection)

    def set_last_valid_index(self, index: int):
        if 0 <= index < self.count() and self.itemData(index):
            self._last_valid_index = index

    def _find_match(self, text: str) -> int:
        lowered = text.lower()
        exact = []
        partial = []
        for index in range(self.count()):
            if not self.itemData(index):
                continue
            label = self.itemText(index)
            if label == text:
                return index
            if label.lower() == lowered:
                exact.append(index)
            elif lowered in label.lower():
                partial.append(index)
        if exact:
            return exact[0]
        if len(partial) == 1:
            return partial[0]
        return -1

    def _restore_valid_selection(self):
        if self.count() == 0:
            return
        text = self.currentText().strip()
        for index in range(self.count()):
            if self.itemData(index) and self.itemText(index) == text:
                self._last_valid_index = index
                return
        if (
            0 <= self._last_valid_index < self.count()
            and self.itemData(self._last_valid_index)
        ):
            self.setCurrentIndex(self._last_valid_index)

    def _onReturnPressed(self):
        text = self.currentText().strip()
        if not text:
            self._restore_valid_selection()
            return
        match = self._find_match(text)
        if match >= 0:
            self.setCurrentIndex(match)
        else:
            self._restore_valid_selection()


class ModelSelectSettingCard(SettingCard):
    """模型下拉选择卡片：自动扫描模型目录，也允许手动选择外部文件夹。"""

    def __init__(
        self,
        configItem: ConfigItem,
        icon,
        title: str,
        content: str,
        scan_root: Path,
        model_kind: str,
        parent=None,
    ):
        super().__init__(icon, title, content, parent)
        self.configItem = configItem
        self.scan_root = Path(scan_root)
        self.model_kind = model_kind
        self._syncing = False

        self.comboBox = SearchableModelComboBox(self)
        self.comboBox.setMinimumWidth(300)
        self.comboBox.setPlaceholderText(self.tr("输入模型名称搜索或点击下拉选择"))

        self.browseButton = PushButton(self)
        self.browseButton.setText(self.tr("选择文件夹"))
        self.browseButton.setIcon(FIF.FOLDER_ADD)

        self.openButton = PushButton(self)
        self.openButton.setText(self.tr("打开"))
        self.openButton.setIcon(FIF.FOLDER)

        self.hBoxLayout.addWidget(self.comboBox, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(6)
        self.hBoxLayout.addWidget(self.browseButton)
        self.hBoxLayout.addSpacing(4)
        self.hBoxLayout.addWidget(self.openButton)
        self.hBoxLayout.addSpacing(16)

        self._load_candidates()
        self.comboBox.currentIndexChanged.connect(self._on_combo_changed)
        self.browseButton.clicked.connect(self._browse)
        self.openButton.clicked.connect(self._open)
        configItem.valueChanged.connect(self._on_config_changed)

    def showEvent(self, event):
        super().showEvent(event)
        # 每次显示页面时重新扫描，运行期间新增的模型也能出现在下拉框里
        self._load_candidates()

    def _candidate_paths(self):
        candidates = []
        if self.scan_root.is_dir():
            for entry in sorted(self.scan_root.iterdir(), key=lambda p: p.name.lower()):
                if entry.is_dir() and _read_model_kind(entry) == self.model_kind:
                    candidates.append(entry)
        return candidates

    def _load_candidates(self, current=None):
        if self._syncing:
            return
        self._syncing = True
        try:
            if current is None:
                current = str(qconfig.get(self.configItem) or "")
            current = str(current or "").strip()

            self.comboBox.clear()
            seen = set()
            for path in self._candidate_paths():
                self.comboBox.addItem(path.name, userData=str(path))
                seen.add(_norm_path(path))

            if current:
                current_key = _norm_path(current)
                if current_key not in seen:
                    current_path = Path(current).expanduser()
                    label = current_path.name or current
                    existing_labels = {
                        self.comboBox.itemText(i) for i in range(self.comboBox.count())
                    }
                    if label in existing_labels:
                        label = current
                    self.comboBox.addItem(label, userData=current)
                    seen.add(current_key)

            if self.comboBox.count() == 0:
                self.comboBox.addItem(self.tr("未找到模型"), userData="")
                self.comboBox.setEnabled(False)
                self.comboBox.set_last_valid_index(-1)
            else:
                self.comboBox.setEnabled(True)
                target_key = _norm_path(current) if current else ""
                target_index = -1
                for i in range(self.comboBox.count()):
                    item_data = self.comboBox.itemData(i)
                    if item_data and target_key and _norm_path(item_data) == target_key:
                        target_index = i
                        break
                target_index = target_index if target_index >= 0 else 0
                self.comboBox.setCurrentIndex(target_index)
                self.comboBox.set_last_valid_index(target_index)

            self._setup_completer()
            self.comboBox.setToolTip(current)
        finally:
            self._syncing = False

    def _setup_completer(self):
        labels = [
            self.comboBox.itemText(i)
            for i in range(self.comboBox.count())
            if self.comboBox.itemData(i)
        ]
        completer = QCompleter(labels, self)
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        completer.setFilterMode(Qt.MatchContains)
        completer.setMaxVisibleItems(12)
        self.comboBox.setCompleter(completer)

    def _on_combo_changed(self, index):
        if self._syncing or index < 0:
            return
        path = self.comboBox.itemData(index) or ""
        if not path:
            return
        self.comboBox.set_last_valid_index(index)
        self._syncing = True
        try:
            qconfig.set(self.configItem, path)
        finally:
            self._syncing = False
        self.comboBox.setToolTip(path)

    def _on_config_changed(self, value):
        if self._syncing:
            return
        self._load_candidates(str(value or ""))

    def _browse(self):
        raw = str(qconfig.get(self.configItem) or "").strip()
        current_path = Path(raw).expanduser() if raw else None
        if current_path and current_path.is_dir():
            start_dir = str(current_path)
        elif self.scan_root.is_dir():
            start_dir = str(self.scan_root)
        else:
            start_dir = os.path.expanduser("~")
        selected = QFileDialog.getExistingDirectory(
            self, self.tr("选择模型文件夹"), start_dir
        )
        if not selected:
            return
        selected = os.path.normpath(selected)
        if raw and _norm_path(selected) == _norm_path(raw):
            self._load_candidates(selected)
            return
        self._syncing = True
        try:
            qconfig.set(self.configItem, selected)
        finally:
            self._syncing = False
        self._load_candidates(selected)

    def _open(self):
        raw = str(qconfig.get(self.configItem) or "").strip()
        path = Path(raw).expanduser() if raw else None
        if path and path.is_dir():
            try:
                open_folder(str(path))
            except OSError as exc:
                InfoBar.warning(
                    title=self.tr("无法打开文件夹"),
                    content=str(exc),
                    duration=3000,
                    parent=self.window(),
                )
        else:
            InfoBar.warning(
                title=self.tr("目录不存在"),
                content=str(path or ""),
                duration=3000,
                parent=self.window(),
            )


class LocalASRInfoWidget(QWidget):
    def __init__(
        self,
        parent=None,
        model: TranscribeModelEnum | None = None,
    ):
        super().__init__(parent)
        self.model = model
        self.setup_ui()

    def setup_ui(self):
        self.main_layout = QVBoxLayout(self)

        self.scrollArea = SingleDirectionScrollArea(orient=Qt.Vertical, parent=self)
        self.scrollArea.setStyleSheet(
            "QScrollArea{background: transparent; border: none}"
        )

        self.container = QWidget(self)
        self.container.setStyleSheet("QWidget{background: transparent}")
        self.containerLayout = QVBoxLayout(self.container)

        if self.model == TranscribeModelEnum.QWEN3_ASR:
            self._setup_qwen_ui()
        elif self.model == TranscribeModelEnum.MOSS_ASR:
            self._setup_moss_ui()

        self.containerLayout.addStretch(1)
        self.scrollArea.setWidget(self.container)
        self.scrollArea.setWidgetResizable(True)
        self.main_layout.addWidget(self.scrollArea)

    def _setup_qwen_ui(self):
        self.setting_group = SettingCardGroup(self.tr("Qwen3-ASR 设置"), self)

        self.asr_dir_card = ModelSelectSettingCard(
            cfg.qwen3_asr_dir,
            FIF.ROBOT,
            self.tr("ASR 模型"),
            self.tr("选择ASR模型"),
            QWEN_MODELS_ROOT,
            "qwen_asr",
            self.setting_group,
        )
        self.aligner_dir_card = ModelSelectSettingCard(
            cfg.qwen3_aligner_dir,
            FIF.ROBOT,
            self.tr("对齐模型"),
            self.tr("选择对齐模型"),
            QWEN_MODELS_ROOT,
            "forced_aligner",
            self.setting_group,
        )

        self.device_card = ComboBoxSettingCard(
            cfg.qwen3_device,
            FIF.IOT,
            self.tr("运行设备"),
            self.tr("模型运行设备（auto 优先 CUDA，不可用时回退 CPU）"),
            ["auto", "cuda", "cpu"],
            self.setting_group,
        )
        self.language_card = ComboBoxSettingCard(
            cfg.transcribe_language,
            FIF.LANGUAGE,
            self.tr("源语言"),
            self.tr("音视频中说话的语言，默认根据前30秒自动识别"),
            [lang.value for lang in TranscribeLanguageEnum],
            self.setting_group,
        )
        self.language_card.comboBox.setMaxVisibleItems(6)

        self.vad_group = SettingCardGroup(self.tr("VAD设置"), self)
        self.vad_filter_card = SwitchSettingCard(
            FIF.CHECKBOX,
            self.tr("VAD过滤"),
            self.tr("过滤无人声语音片断，减少幻觉"),
            cfg.qwen3_vad_filter,
            self.vad_group,
        )
        self.vad_threshold_card = DoubleSpinBoxSettingCard(
            cfg.qwen3_vad_threshold,
            FIF.VOLUME,
            self.tr("VAD阈值"),
            self.tr("语音概率阈值，高于此值视为语音"),
            minimum=0.00,
            maximum=1.00,
            decimals=2,
            step=0.05,
        )
        self.vad_method_card = ComboBoxSettingCard(
            cfg.qwen3_vad_method,
            FIF.MUSIC,
            self.tr("VAD方法"),
            self.tr("选择VAD检测方法"),
            [method.value for method in LOCAL_VAD_METHODS],
            self.vad_group,
        )
        self.vad_group.addSettingCard(self.vad_filter_card)
        self.vad_group.addSettingCard(self.vad_threshold_card)
        self.vad_group.addSettingCard(self.vad_method_card)

        self.setting_group.addSettingCard(self.asr_dir_card)
        self.setting_group.addSettingCard(self.aligner_dir_card)
        self.setting_group.addSettingCard(self.device_card)
        self.setting_group.addSettingCard(self.language_card)

        self.other_group = SettingCardGroup(self.tr("其他设置"), self)
        self.ff_mdx_kim2_card = SwitchSettingCard(
            FIF.MUSIC,
            self.tr("人声分离"),
            self.tr("处理前使用MDX-Net降噪，分离人声和背景音乐"),
            cfg.qwen3_ff_mdx_kim2,
            self.other_group,
        )
        self.one_word_card = SwitchSettingCard(
            FIF.UNIT,
            self.tr("单字时间戳"),
            self.tr("开启生成单字级时间戳；关闭后使用原始分段断句"),
            cfg.qwen3_one_word,
            self.other_group,
        )
        self.prompt_card = LineEditSettingCard(
            cfg.qwen3_prompt,
            FIF.CHAT,
            self.tr("提示词"),
            self.tr("可选的提示词,默认空"),
            "",
            self.other_group,
        )
        self.prompt_card.lineEdit.setToolTip(
            self.tr("可选上下文/术语提示，作为 Qwen3-ASR 的 context 传入")
        )
        self.other_group.addSettingCard(self.ff_mdx_kim2_card)
        self.other_group.addSettingCard(self.one_word_card)
        self.other_group.addSettingCard(self.prompt_card)

        self.containerLayout.addWidget(self.setting_group)
        self.containerLayout.addWidget(self.vad_group)
        self.containerLayout.addWidget(self.other_group)

        self.device_card.comboBox.setMinimumWidth(200)
        self.language_card.comboBox.setMinimumWidth(200)
        self.vad_method_card.comboBox.setMinimumWidth(200)
        self.prompt_card.lineEdit.setMinimumWidth(200)
        self.vad_filter_card.checkedChanged.connect(self._on_vad_filter_toggled)
        self._on_vad_filter_toggled(cfg.qwen3_vad_filter.value)

    def _on_vad_filter_toggled(self, checked: bool):
        self.vad_threshold_card.setEnabled(bool(checked))
        self.vad_method_card.setEnabled(bool(checked))

    def _setup_moss_ui(self):
        self.setting_group = SettingCardGroup(self.tr("MOSS-Transcribe 设置"), self)

        self.model_card = ModelSelectSettingCard(
            cfg.moss_model_dir,
            FIF.ROBOT,
            self.tr("模型"),
            self.tr("选择ASR模型"),
            MOSS_MODELS_ROOT,
            "moss",
            self.setting_group,
        )
        self.aligner_card = ModelSelectSettingCard(
            cfg.moss_aligner_dir,
            FIF.ROBOT,
            self.tr("对齐模型"),
            self.tr("选择对齐模型"),
            QWEN_MODELS_ROOT,
            "forced_aligner",
            self.setting_group,
        )

        self.device_card = ComboBoxSettingCard(
            cfg.moss_device,
            FIF.IOT,
            self.tr("运行设备"),
            self.tr("模型运行设备（auto 优先 CUDA，不可用时回退 CPU）"),
            ["auto", "cuda", "cpu"],
            self.setting_group,
        )

        self.setting_group.addSettingCard(self.model_card)
        self.setting_group.addSettingCard(self.aligner_card)
        self.setting_group.addSettingCard(self.device_card)

        self.vad_group = SettingCardGroup(self.tr("VAD设置"), self)
        self.vad_filter_card = SwitchSettingCard(
            FIF.CHECKBOX,
            self.tr("VAD过滤"),
            self.tr("过滤无人声语音片断，减少幻觉"),
            cfg.moss_vad_filter,
            self.vad_group,
        )
        self.vad_threshold_card = DoubleSpinBoxSettingCard(
            cfg.moss_vad_threshold,
            FIF.VOLUME,
            self.tr("VAD阈值"),
            self.tr("语音概率阈值，高于此值视为语音"),
            minimum=0.00,
            maximum=1.00,
            decimals=2,
            step=0.05,
        )
        self.vad_method_card = ComboBoxSettingCard(
            cfg.moss_vad_method,
            FIF.MUSIC,
            self.tr("VAD方法"),
            self.tr("选择VAD检测方法"),
            [method.value for method in LOCAL_VAD_METHODS],
            self.vad_group,
        )
        self.vad_group.addSettingCard(self.vad_filter_card)
        self.vad_group.addSettingCard(self.vad_threshold_card)
        self.vad_group.addSettingCard(self.vad_method_card)

        self.other_group = SettingCardGroup(self.tr("其他设置"), self)
        self.ff_mdx_kim2_card = SwitchSettingCard(
            FIF.MUSIC,
            self.tr("人声分离"),
            self.tr("处理前使用MDX-Net降噪，分离人声和背景音乐"),
            cfg.moss_ff_mdx_kim2,
            self.other_group,
        )
        self.one_word_card = SwitchSettingCard(
            FIF.UNIT,
            self.tr("单字时间戳"),
            self.tr("开启生成单字级时间戳；关闭后使用原始分段断句"),
            cfg.moss_one_word,
            self.other_group,
        )
        self.keep_speaker_card = SwitchSettingCard(
            FIF.SPEAKERS,
            self.tr("保留说话人"),
            self.tr("在字幕文本前添加说话人编号，例如 S0: 文本"),
            cfg.moss_keep_speaker,
            self.other_group,
        )
        self.prompt_card = LineEditSettingCard(
            cfg.moss_prompt,
            FIF.CHAT,
            self.tr("提示词"),
            self.tr("可选的提示词,默认空"),
            "",
            self.other_group,
        )
        self.prompt_card.lineEdit.setToolTip(
            self.tr("留空使用默认提示词；填写内容会追加到 MOSS 默认格式提示词之后")
        )
        self.other_group.addSettingCard(self.ff_mdx_kim2_card)
        self.other_group.addSettingCard(self.one_word_card)
        self.other_group.addSettingCard(self.keep_speaker_card)
        self.other_group.addSettingCard(self.prompt_card)

        self.containerLayout.addWidget(self.setting_group)
        self.containerLayout.addWidget(self.vad_group)
        self.containerLayout.addWidget(self.other_group)

        self.device_card.comboBox.setMinimumWidth(200)
        self.vad_method_card.comboBox.setMinimumWidth(200)
        self.prompt_card.lineEdit.setMinimumWidth(200)
        self.vad_filter_card.checkedChanged.connect(self._on_vad_filter_toggled)
        self._on_vad_filter_toggled(cfg.moss_vad_filter.value)