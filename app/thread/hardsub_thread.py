"""硬字幕提取的后台线程：加载预览、自动检测区域、流式提取。"""

from __future__ import annotations

from typing import Optional

from PyQt5.QtCore import QThread, pyqtSignal

from app.core.hardsub.config import HardsubConfig
from app.core.ocr.base import OcrEngine


class HardsubPrepareThread(QThread):
    """探测视频尺寸/时长并抽首帧预览。"""

    ready = pyqtSignal(int, int, float, object)
    error = pyqtSignal(str)

    def __init__(self, video_path: str, parent=None) -> None:
        super().__init__(parent)
        self._video_path = video_path

    def run(self) -> None:
        try:
            from app.core.hardsub.frames import grab_frame, probe_dimensions

            dims = probe_dimensions(self._video_path)
            if dims is None:
                self.error.emit("无法读取视频信息，请确认文件是有效视频")
                return
            width, height, _, duration = dims
            frame = grab_frame(
                self._video_path, min(max(0.0, duration * 0.1), 2.0), max_width=1280
            )
            self.ready.emit(int(width), int(height), float(duration), frame)
        except Exception as exc:  # noqa: BLE001
            self.error.emit(str(exc))


class HardsubRegionThread(QThread):
    """自动检测字幕区域。"""

    progress = pyqtSignal(int, str)
    detected = pyqtSignal(object)
    error = pyqtSignal(str)

    def __init__(
        self,
        video_path: str,
        engine: OcrEngine,
        sample_count: int = 20,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._video_path = video_path
        self._engine = engine
        self._sample_count = sample_count

    def run(self) -> None:
        try:
            from app.core.hardsub.region import detect_subtitle_region

            self.progress.emit(0, "正在检测字幕区域...")
            result = detect_subtitle_region(
                self._video_path,
                self._engine,
                self._sample_count,
                on_progress=lambda pct: self.progress.emit(pct, "正在检测字幕区域..."),
            )
            self.detected.emit(result)
        except Exception as exc:  # noqa: BLE001
            self.error.emit(str(exc))


class HardsubExtractThread(QThread):
    """流式提取硬字幕。"""

    progress = pyqtSignal(int, str)
    cue_ready = pyqtSignal(object)
    result_ready = pyqtSignal(object)
    error = pyqtSignal(str)

    def __init__(
        self,
        config: HardsubConfig,
        engine: OcrEngine,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._engine = engine
        self._cancel_requested = False

    def cancel(self) -> None:
        self._cancel_requested = True

    def run(self) -> None:
        try:
            from app.core.hardsub.pipeline import extract_hardsub

            data = extract_hardsub(
                self._config,
                self._engine,
                on_cue=lambda cue: self.cue_ready.emit(cue),
                on_progress=lambda p: self.progress.emit(
                    p.percent, f"已识别 {p.cue_count} 条"
                ),
                should_cancel=lambda: self._cancel_requested,
            )
            self.result_ready.emit(data)
        except Exception as exc:  # noqa: BLE001
            self.error.emit(str(exc))
