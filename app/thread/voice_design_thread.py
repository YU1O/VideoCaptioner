"""后台线程：调用通用音色设计引擎生成试听音频。"""

from __future__ import annotations

from PyQt5.QtCore import QThread, pyqtSignal

from app.core.voice_design import (
    VoiceDesignRequest,
    get_voice_design_engine,
)


class VoiceDesignThread(QThread):
    progress = pyqtSignal(str)
    finished = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, engine_id: str, request: VoiceDesignRequest, parent=None):
        super().__init__(parent)
        self._engine_id = engine_id
        self._request = request

    def run(self) -> None:
        try:
            engine = get_voice_design_engine(self._engine_id)
            result = engine.design(self._request, progress=self.progress.emit)
            self.finished.emit(result.audio_path)
        except Exception as exc:  # noqa: BLE001
            self.error.emit(str(exc))
