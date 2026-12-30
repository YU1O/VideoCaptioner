"""参考音频选择框：下拉列出 voice_presets 预设，支持拖入外部音频。"""

from __future__ import annotations

from pathlib import Path

from PyQt5.QtCore import pyqtSignal
from qfluentwidgets import ComboBox

from app.common.local_paths import get_voice_presets_dir
from app.core.dubbing.voice_presets import (
    PRESET_AUDIO_EXTENSIONS,
    is_voice_preset_path,
    list_voice_presets,
)

_BROWSE_VALUE = "__browse__"
_EMPTY_LABEL = "未选择参考音频"


class VoicePresetCombo(ComboBox):
    """第一项为未选择，中间是预设目录里的音频，最后一项是浏览外部音频。"""

    pathChanged = pyqtSignal(str)
    browseRequested = pyqtSignal()

    def __init__(
        self,
        parent=None,
        empty_label: str = _EMPTY_LABEL,
        directory: str | Path | None = None,
    ):
        super().__init__(parent)
        self._directory = Path(directory) if directory else None
        self._empty_label = empty_label
        self._current_path = ""
        self._updating = False
        self.setMinimumWidth(260)
        self.setAcceptDrops(True)
        self.currentIndexChanged.connect(self._on_index_changed)
        self.refresh_presets(keep_path=False)

    def _root(self) -> Path:
        return self._directory if self._directory else get_voice_presets_dir(ensure=True)

    def path(self) -> str:
        return self._current_path

    def _preset_files(self) -> list[Path]:
        try:
            return list_voice_presets(self._root())
        except Exception:
            return []

    def refresh_presets(self, keep_path: bool = True) -> None:
        path = self._current_path if keep_path else ""
        self._updating = True
        try:
            self.clear()
            self.addItem(self._empty_label, userData="")
            for preset in self._preset_files():
                self.addItem(preset.name, userData=str(preset))
            if path and not is_voice_preset_path(path, self._root()):
                if Path(path).is_file():
                    self.addItem(f"外部音频：{Path(path).name}", userData=path)
            self.addItem("浏览其他音频…", userData=_BROWSE_VALUE)
        finally:
            self._updating = False
        self._select_path(path)

    def _select_path(self, path: str) -> None:
        path = str(path or "").strip()
        index = -1
        if path:
            for i in range(self.count()):
                if str(self.itemData(i) or "") == path:
                    index = i
                    break
        if index < 0:
            index = 0
        self._updating = True
        try:
            self.setCurrentIndex(index)
            self._current_path = path if index > 0 else ""
            self.setToolTip(self._current_path)
        finally:
            self._updating = False

    def set_path(self, path: str, emit: bool = True) -> None:
        path = str(path or "").strip()
        normalized = str(Path(path)) if path else ""
        if normalized and not is_voice_preset_path(normalized, self._root()):
            if not any(
                str(self.itemData(i) or "") == normalized
                for i in range(self.count())
            ):
                # 在“浏览其他音频…”之前插入临时外部文件项
                insert_at = max(0, self.count() - 1)
                self._updating = True
                try:
                    self.insertItem(
                        insert_at, f"外部音频：{Path(normalized).name}", userData=normalized
                    )
                finally:
                    self._updating = False
        changed = normalized != self._current_path
        self._select_path(normalized)
        if emit and changed:
            self.pathChanged.emit(self._current_path)

    def _on_index_changed(self, index: int) -> None:
        if self._updating or index < 0:
            return
        data = str(self.itemData(index) or "")
        if data == _BROWSE_VALUE:
            self._select_path(self._current_path)
            self.browseRequested.emit()
            return
        previous = self._current_path
        self._current_path = data
        self.setToolTip(self._current_path)
        if data != previous:
            self.pathChanged.emit(self._current_path)

    def _showComboMenu(self) -> None:
        self.refresh_presets(keep_path=True)
        super()._showComboMenu()

    def _matching_drop_path(self, event) -> str | None:
        if not event.mimeData().hasUrls():
            return None
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path and Path(path).is_file():
                if Path(path).suffix.lower() in PRESET_AUDIO_EXTENSIONS:
                    return str(Path(path))
        return None

    def dragEnterEvent(self, event) -> None:
        if self._matching_drop_path(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        path = self._matching_drop_path(event)
        if not path:
            event.ignore()
            return
        self.set_path(path)
        event.acceptProposedAction()
