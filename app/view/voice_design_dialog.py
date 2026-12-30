"""通用“设计音色”对话框：生成试听后，满意再手动保存为预设。"""

from __future__ import annotations

import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from PyQt5.QtCore import QUrl, pyqtSignal
from PyQt5.QtMultimedia import QMediaContent, QMediaPlayer
from PyQt5.QtWidgets import QInputDialog, QMessageBox, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    MessageBoxBase,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SubtitleLabel,
    TextEdit,
)

from app.core.dubbing.voice_presets import save_voice_preset
from app.core.voice_design import (
    VoiceDesignRequest,
    get_voice_design_engine,
    list_voice_design_engines,
    release_voice_design_engines,
)
from app.thread.voice_design_thread import VoiceDesignThread


class VoiceDesignDialog(MessageBoxBase):
    """音色设计弹窗；引擎通过注册表加载，不绑定具体模型。"""

    presetSaved = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._infos = list_voice_design_engines()
        self._temp_dir = Path(tempfile.mkdtemp(prefix="vc-voice-design-"))
        self._thread: VoiceDesignThread | None = None
        self._audio_path = ""
        self._player = QMediaPlayer(self)
        self.setWindowTitle("设计音色")
        self.yesButton.hide()
        self.cancelButton.setText("关闭")
        self.widget.setMinimumWidth(720)
        self._build_ui()
        self._on_engine_changed(0)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        self.titleLabel = SubtitleLabel("设计音色", self)
        self.introLabel = CaptionLabel(
            "选择音色设计引擎，填写音色描述生成试听音频；满意后点击“保存为预设”。",
            self,
        )
        self.introLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.introLabel)

        engine_row = QHBoxLayout()
        engine_row.setSpacing(10)
        engine_row.addWidget(BodyLabel("设计引擎", self))
        self.engineCombo = ComboBox(self)
        for info in self._infos:
            self.engineCombo.addItem(info.name, userData=info.id)
        self.engineCombo.setMinimumWidth(280)
        self.engineCombo.currentIndexChanged.connect(self._on_engine_changed)
        engine_row.addWidget(self.engineCombo)
        engine_row.addStretch(1)
        self.viewLayout.addLayout(engine_row)
        self.engineHint = CaptionLabel("", self)
        self.engineHint.setWordWrap(True)
        self.viewLayout.addWidget(self.engineHint)

        self.viewLayout.addWidget(BodyLabel("音色描述", self))
        self.descriptionEdit = TextEdit(self)
        self.descriptionEdit.setMinimumHeight(88)
        self.descriptionEdit.setPlaceholderText(
            "例如：温柔知性的年轻女声，语速适中，吐字清晰，尾音轻柔。"
        )
        self.viewLayout.addWidget(self.descriptionEdit)

        self.viewLayout.addWidget(BodyLabel("试听文本", self))
        self.textEdit = TextEdit(self)
        self.textEdit.setMinimumHeight(64)
        self.textEdit.setPlaceholderText("输入要念出来的文字")
        self.textEdit.setPlainText("你好，这是一段音色试听。")
        self.viewLayout.addWidget(self.textEdit)

        lang_row = QHBoxLayout()
        lang_row.setSpacing(10)
        lang_row.addWidget(BodyLabel("朗读语言", self))
        self.langCombo = ComboBox(self)
        self.langCombo.setMinimumWidth(180)
        lang_row.addWidget(self.langCombo)
        lang_row.addStretch(1)
        self.viewLayout.addLayout(lang_row)

        action_row = QHBoxLayout()
        action_row.setSpacing(10)
        self.generateBtn = PrimaryPushButton(FIF.SYNC, "生成试听", self)
        self.generateBtn.clicked.connect(self._on_generate)
        action_row.addWidget(self.generateBtn)
        self.statusLabel = CaptionLabel("填写音色描述后点击“生成试听”", self)
        self.statusLabel.setWordWrap(True)
        action_row.addWidget(self.statusLabel, 1)
        self.viewLayout.addLayout(action_row)

        self.progressBar = ProgressBar(self)
        self.progressBar.setVisible(False)
        self.viewLayout.addWidget(self.progressBar)

        result_row = QHBoxLayout()
        result_row.setSpacing(10)
        result_row.addWidget(BodyLabel("生成结果", self))
        self.playBtn = PushButton(FIF.PLAY, "试听", self)
        self.playBtn.setEnabled(False)
        self.playBtn.clicked.connect(self._play_result)
        result_row.addWidget(self.playBtn)
        self.saveBtn = PushButton(FIF.SAVE, "保存为预设", self)
        self.saveBtn.setEnabled(False)
        self.saveBtn.clicked.connect(self._on_save_preset)
        result_row.addWidget(self.saveBtn)
        self.resultHint = CaptionLabel("生成后可试听，满意再手动保存", self)
        result_row.addWidget(self.resultHint, 1)
        self.viewLayout.addLayout(result_row)
        self.viewLayout.setSpacing(10)

    # -------------------------------------------------------------- engines
    def _current_info(self):
        index = self.engineCombo.currentIndex()
        if 0 <= index < len(self._infos):
            return self._infos[index]
        return self._infos[0] if self._infos else None

    def _on_engine_changed(self, _index: int) -> None:
        info = self._current_info()
        if info is None:
            self.engineHint.setText("没有可用的音色设计引擎")
            self.generateBtn.setEnabled(False)
            return
        self.engineHint.setText(info.description)
        if info.example_description:
            self.descriptionEdit.setPlaceholderText(
                f"例如：{info.example_description}"
            )
        self.langCombo.clear()
        for label, value in info.languages:
            self.langCombo.addItem(label, userData=value)
        default_index = 0
        for i, (_, value) in enumerate(info.languages):
            if value == info.default_language:
                default_index = i
                break
        if info.languages:
            self.langCombo.setCurrentIndex(default_index)
        try:
            problem = get_voice_design_engine(info.id).check_ready()
        except Exception as exc:  # noqa: BLE001
            problem = str(exc)
        if problem:
            self.engineHint.setText(f"{info.description}\n当前不可用：{problem}")
            self.generateBtn.setEnabled(False)
        else:
            self.generateBtn.setEnabled(True)

    # ----------------------------------------------------------- generation
    def _is_busy(self) -> bool:
        return bool(self._thread and self._thread.isRunning())

    def _on_generate(self) -> None:
        if self._is_busy():
            return
        info = self._current_info()
        if info is None:
            return
        description = self.descriptionEdit.toPlainText().strip()
        text = self.textEdit.toPlainText().strip()
        if not description:
            self._warn("请填写音色描述")
            return
        if not text:
            self._warn("请填写试听文本")
            return
        language = str(self.langCombo.currentData() or info.default_language)
        output_path = self._temp_dir / (
            f"voice_design_{datetime.now():%Y%m%d_%H%M%S_%f}.wav"
        )
        request = VoiceDesignRequest(
            text=text,
            description=description,
            language=language,
            output_path=str(output_path),
        )
        self._audio_path = ""
        self.playBtn.setEnabled(False)
        self.saveBtn.setEnabled(False)
        self.saveBtn.setText("保存为预设")
        self.generateBtn.setEnabled(False)
        self.generateBtn.setText("生成中…")
        self.progressBar.setRange(0, 0)
        self.progressBar.setVisible(True)
        self.statusLabel.setText("正在准备音色设计模型…")
        self._thread = VoiceDesignThread(info.id, request, self)
        self._thread.progress.connect(self.statusLabel.setText)
        self._thread.finished.connect(self._on_generated)
        self._thread.error.connect(self._on_generate_error)
        self._thread.start()

    def _set_generate_idle(self) -> None:
        self.generateBtn.setText("生成试听")
        info = self._current_info()
        if info is None:
            self.generateBtn.setEnabled(False)
            return
        try:
            problem = get_voice_design_engine(info.id).check_ready()
        except Exception as exc:  # noqa: BLE001
            problem = str(exc)
        self.generateBtn.setEnabled(not problem)

    def _on_generated(self, path: str) -> None:
        self.progressBar.setVisible(False)
        self._set_generate_idle()
        self._audio_path = path
        self.playBtn.setEnabled(True)
        self.saveBtn.setEnabled(True)
        self.resultHint.setText("已生成试听音频；满意后点击“保存为预设”")
        self.statusLabel.setText("试听音频已生成并开始播放")
        self._play_result()

    def _on_generate_error(self, message: str) -> None:
        self.progressBar.setVisible(False)
        self._set_generate_idle()
        self.statusLabel.setText("生成失败")
        self.resultHint.setText("可调整描述或检查模型后重试")
        self._warn(f"音色设计失败：{message}")

    def _play_result(self) -> None:
        if not self._audio_path or not Path(self._audio_path).is_file():
            self._warn("还没有可试听的音频")
            return
        try:
            self._player.stop()
            self._player.setMedia(QMediaContent(QUrl.fromLocalFile(self._audio_path)))
            self._player.setVolume(80)
            self._player.play()
        except Exception as exc:  # noqa: BLE001
            self._warn(f"无法试听：{exc}")

    def _on_save_preset(self) -> None:
        if not self._audio_path or not Path(self._audio_path).is_file():
            self._warn("还没有可保存的试听音频")
            return
        default_name = f"音色设计_{datetime.now():%Y%m%d_%H%M%S}"
        name, ok = QInputDialog.getText(
            self, "保存为预设音色", "预设音色名称：", text=default_name
        )
        if not ok or not name.strip():
            return
        try:
            try:
                saved = save_voice_preset(self._audio_path, name)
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
                saved = save_voice_preset(self._audio_path, name, overwrite=True)
        except Exception as exc:  # noqa: BLE001
            self._warn(f"保存预设失败：{exc}")
            return
        self.saveBtn.setText("已保存为预设")
        self.saveBtn.setEnabled(False)
        self.resultHint.setText(f"已保存：{saved.name}")
        self.statusLabel.setText("已保存为预设音色")
        self.presetSaved.emit(str(saved))
        InfoBar.success(
            title="已保存为预设",
            content=f"预设音色：{saved.name}",
            duration=3000,
            position=InfoBarPosition.TOP,
            parent=self,
        )

    # --------------------------------------------------------------- lifecycle
    def _cleanup(self) -> None:
        try:
            self._player.stop()
        except Exception:
            pass
        release_voice_design_engines()
        try:
            shutil.rmtree(self._temp_dir, ignore_errors=True)
        except Exception:
            pass

    def reject(self) -> None:
        if self._is_busy():
            InfoBar.info(
                title="正在生成",
                content="音色设计还在进行中，请稍候再关闭",
                duration=2500,
                position=InfoBarPosition.TOP,
                parent=self,
            )
            return
        self._cleanup()
        super().reject()

    def closeEvent(self, event) -> None:
        if self._is_busy():
            event.ignore()
            return
        self._cleanup()
        super().closeEvent(event)

    def _warn(self, message: str) -> None:
        InfoBar.warning(
            title="提示",
            content=str(message),
            duration=5000,
            position=InfoBarPosition.TOP,
            parent=self,
        )
