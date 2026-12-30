"""硬字幕提取页：选择视频 → 自动/手动字幕区域 → OCR 提取 → 校对 → 导出字幕。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from PyQt5.QtCore import Qt, QRectF, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QScrollArea,
    QSpinBox,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SubtitleLabel,
    TableWidget,
)
import numpy as np

from app.common.config import cfg
from app.common.local_paths import resolve_paddle_ocr_home
from app.core.bk_asr.asr_data import ASRData, ASRDataSeg
from app.core.hardsub.config import HardsubConfig, RecognizeMode, mode_interval
from app.core.hardsub.pipeline import default_bottom_roi
from app.core.ocr import (
    OCR_LANGUAGE_LABELS,
    OCR_LANGUAGES,
    create_paddle_ocr_engine,
    paddle_ocr_ready,
)
from app.thread.hardsub_thread import (
    HardsubExtractThread,
    HardsubPrepareThread,
    HardsubRegionThread,
)

_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".flv", ".m4v", ".ts"}


def _fmt_ts(ms: int) -> str:
    s, msec = divmod(max(0, int(ms)), 1000)
    return f"{s // 60:02d}:{s % 60:02d}.{msec // 10:02d}"


def _to_pixmap(arr: Optional[np.ndarray]) -> Optional[QPixmap]:
    if arr is None:
        return None
    try:
        contiguous = np.ascontiguousarray(arr)
        h, w, _ = contiguous.shape
        qimg = QImage(
            contiguous.data, w, h, contiguous.strides[0], QImage.Format_RGB888
        )
        return QPixmap.fromImage(qimg.copy())
    except Exception:
        return None


class _FramePreview(QWidget):
    """按比例显示视频帧，并叠加当前 ROI 选框（坐标均为原始视频像素）。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(220)
        self.setStyleSheet("background: #151515; border-radius: 10px;")
        self._pix: Optional[QPixmap] = None
        self._src_size = (0, 0)
        self._roi: Optional[tuple[int, int, int, int]] = None

    def clear(self) -> None:
        self._pix = None
        self._src_size = (0, 0)
        self._roi = None
        self.update()

    def set_frame(self, pix: Optional[QPixmap], width: int, height: int) -> None:
        self._pix = pix
        self._src_size = (max(0, width), max(0, height))
        self.update()

    def set_roi(self, roi: Optional[tuple[int, int, int, int]]) -> None:
        self._roi = roi
        self.update()

    def _display_rect(self) -> QRectF:
        if self._pix is None:
            return QRectF()
        pw, ph = self._pix.width(), self._pix.height()
        if pw <= 0 or ph <= 0:
            return QRectF()
        scale = min(self.width() / pw, self.height() / ph)
        dw, dh = pw * scale, ph * scale
        return QRectF((self.width() - dw) / 2.0, (self.height() - dh) / 2.0, dw, dh)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#151515"))
        if self._pix is None:
            p.setPen(QColor("#8a8a8a"))
            p.drawText(self.rect(), Qt.AlignCenter, "选择视频后显示预览")
            return
        rect = self._display_rect()
        p.drawPixmap(rect.toRect(), self._pix)
        if self._roi and self._src_size[0] > 0 and self._src_size[1] > 0:
            sx = rect.width() / self._src_size[0]
            sy = rect.height() / self._src_size[1]
            x, y, w, h = self._roi
            roi_rect = QRectF(rect.x() + x * sx, rect.y() + y * sy, w * sx, h * sy)
            p.setPen(QPen(QColor("#28f08b"), 2))
            p.setBrush(QColor(40, 240, 139, 36))
            p.drawRect(roi_rect)


class HardsubInterface(QWidget):
    """本地硬字幕提取工作台。"""

    send_to_subtitle = pyqtSignal(str, str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent=parent)
        self.setObjectName("hardsubInterface")
        self.setWindowTitle(self.tr("硬字幕提取"))
        self.setAcceptDrops(True)

        self._video_path: Optional[str] = None
        self._width = 0
        self._height = 0
        self._duration = 0.0
        self._roi_manual = False
        self._font_height: Optional[float] = None
        self._engines: list = []
        self._engine_key: Optional[tuple] = None
        self._prepare_thread: Optional[HardsubPrepareThread] = None
        self._region_thread: Optional[HardsubRegionThread] = None
        self._extract_thread: Optional[HardsubExtractThread] = None
        self._updating_roi = False
        self._busy = False
        self._auto_saved_path: Optional[str] = None
        self._loading_cues = False
        self._table_dirty = False

        self._build_ui()
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(1000)
        self._autosave_timer.timeout.connect(self._on_autosave_timeout)
        self.table.itemChanged.connect(self._on_table_item_changed)
        self._set_roi_controls_enabled(False)
        self._update_service_label()

    @staticmethod
    def _setting_label(text: str, parent: QWidget) -> CaptionLabel:
        label = CaptionLabel(text, parent)
        label.setMinimumWidth(72)
        label.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        return label

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 整页可滚动：内容高度随窗口变化，窗口不够高时可向下滚动查看完整的识别结果区
        self.scrollArea = QScrollArea(self)
        self.scrollArea.setWidgetResizable(True)
        self.scrollArea.setFrameShape(QFrame.NoFrame)
        self.scrollArea.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scrollArea.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        self.scrollWidget = QWidget()
        self.scrollWidget.setObjectName("hardsubScrollWidget")
        self.scrollWidget.setStyleSheet(
            "#hardsubScrollWidget { background: transparent; }"
        )
        self.scrollArea.setWidget(self.scrollWidget)
        outer.addWidget(self.scrollArea)

        root = QVBoxLayout(self.scrollWidget)
        root.setContentsMargins(24, 18, 24, 16)
        root.setSpacing(12)

        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(3)
        self.titleLabel = SubtitleLabel("硬字幕提取", self)
        self.subtitleLabel = CaptionLabel(
            "从视频画面中用本地 PaddleOCR 提取烧录字幕，可校对后导出 SRT/ASS/VTT", self
        )
        self.subtitleLabel.setWordWrap(True)
        titles.addWidget(self.titleLabel)
        titles.addWidget(self.subtitleLabel)
        head.addLayout(titles, 1)
        root.addLayout(head)

        # 顶部左侧：选择视频（与预览区对齐）；右侧：OCR 服务目录（与设置面板对齐）
        control_grid = QGridLayout()
        control_grid.setContentsMargins(0, 0, 0, 0)
        control_grid.setHorizontalSpacing(12)
        control_grid.setVerticalSpacing(10)
        control_grid.setColumnStretch(0, 3)
        control_grid.setColumnStretch(1, 2)

        file_row = QHBoxLayout()
        file_row.setSpacing(8)
        self.fileEdit = LineEdit(self)
        self.fileEdit.setReadOnly(True)
        self.fileEdit.setPlaceholderText("选择视频文件，或把视频拖到本页面")
        self.pickBtn = PushButton(FIF.FOLDER, "选择视频", self)
        self.pickBtn.clicked.connect(self._on_pick_file)
        file_row.addWidget(self.fileEdit, 1)
        file_row.addWidget(self.pickBtn)
        control_grid.addLayout(file_row, 0, 0)

        ocr_row = QHBoxLayout()
        ocr_row.setSpacing(6)
        self.serviceLabel = CaptionLabel("OCR 服务", self)
        self.ocrDirEdit = LineEdit(self)
        self.ocrDirEdit.setReadOnly(True)
        self.ocrDirEdit.setMinimumWidth(130)
        self.ocrDirEdit.setPlaceholderText("Paddle-OCR 项目目录")
        self.ocrDirBtn = PushButton(FIF.FOLDER, "选择目录", self)
        self.ocrDirBtn.clicked.connect(self._on_pick_ocr_dir)
        ocr_row.addWidget(self.serviceLabel)
        ocr_row.addWidget(self.ocrDirEdit, 1)
        ocr_row.addWidget(self.ocrDirBtn)
        control_grid.addLayout(ocr_row, 0, 1)

        # 预览 + 设置
        self.preview = _FramePreview(self)

        panel = QFrame(self)
        panel.setObjectName("hardsubPanel")
        panel.setStyleSheet(
            "QFrame#hardsubPanel { background: rgba(255,255,255,0.04); border-radius: 10px; }"
        )
        side = QVBoxLayout(panel)
        side.setContentsMargins(12, 10, 12, 10)
        side.setSpacing(6)

        side.addWidget(BodyLabel("识别设置", panel))
        row = QHBoxLayout()
        row.addWidget(self._setting_label("抽帧密度", panel))
        self.modeCombo = ComboBox(panel)
        self.modeCombo.addItems(["快速（0.5s）", "标准（0.3s）", "精确（0.2s）"])
        self.modeCombo.setCurrentIndex(1)
        row.addWidget(self.modeCombo, 1)
        side.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(self._setting_label("OCR 设备", panel))
        self.deviceCombo = ComboBox(panel)
        self.deviceCombo.addItems(["GPU", "CPU"])
        self.deviceCombo.setCurrentIndex(
            0 if str(cfg.paddleOcrDevice.value) != "cpu" else 1
        )
        self.deviceCombo.currentIndexChanged.connect(self._on_service_changed)
        row.addWidget(self.deviceCombo, 1)
        side.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(self._setting_label("识别语言", panel))
        self.langCombo = ComboBox(panel)
        for code in OCR_LANGUAGES:
            self.langCombo.addItem(OCR_LANGUAGE_LABELS.get(code, code))
        current_lang = str(cfg.paddleOcrLang.value or "ch")
        self.langCombo.setCurrentIndex(
            OCR_LANGUAGES.index(current_lang) if current_lang in OCR_LANGUAGES else 0
        )
        self.langCombo.currentIndexChanged.connect(self._on_service_changed)
        row.addWidget(self.langCombo, 1)
        side.addLayout(row)

        row = QHBoxLayout()
        row.addWidget(self._setting_label("OCR 并发", panel))
        self.workersCombo = ComboBox(panel)
        self.workersCombo.addItems(["1 个进程", "2 个进程"])
        try:
            workers = int(cfg.get(cfg.paddleOcrWorkers))
        except Exception:
            workers = 2
        self.workersCombo.setCurrentIndex(1 if workers >= 2 else 0)
        self.workersCombo.currentIndexChanged.connect(self._on_workers_changed)
        row.addWidget(self.workersCombo, 1)
        side.addLayout(row)

        side.addSpacing(2)
        side.addWidget(CaptionLabel("字幕区域（原始分辨率像素）", panel))
        roi_grid = QVBoxLayout()
        roi_grid.setSpacing(6)
        self.roi_spins: list[QSpinBox] = []
        for labels in (("X", "Y"), ("W", "H")):
            line = QHBoxLayout()
            for label in labels:
                line.addWidget(CaptionLabel(label, panel))
                spin = QSpinBox(panel)
                spin.setRange(0, 100000)
                spin.valueChanged.connect(self._on_roi_spin_changed)
                self.roi_spins.append(spin)
                line.addWidget(spin, 1)
            roi_grid.addLayout(line)
        side.addLayout(roi_grid)

        btn_row = QHBoxLayout()
        self.autoRegionBtn = PushButton(FIF.SEARCH, "自动检测区域", panel)
        self.autoRegionBtn.clicked.connect(self._on_auto_region)
        self.resetRoiBtn = PushButton(FIF.SYNC, "默认底部", panel)
        self.resetRoiBtn.clicked.connect(self._reset_default_roi)
        btn_row.addWidget(self.autoRegionBtn)
        btn_row.addWidget(self.resetRoiBtn)
        side.addLayout(btn_row)

        self.statusLabel = CaptionLabel("等待选择视频", panel)
        self.statusLabel.setWordWrap(True)
        side.addWidget(self.statusLabel)
        self.progressBar = ProgressBar(panel)
        self.progressBar.setValue(0)
        side.addWidget(self.progressBar)

        action_row = QHBoxLayout()
        self.startBtn = PrimaryPushButton(FIF.PLAY, "开始提取", panel)
        self.startBtn.clicked.connect(self._on_start)
        self.cancelBtn = PushButton(FIF.CLOSE, "取消", panel)
        self.cancelBtn.clicked.connect(self._on_cancel)
        self.cancelBtn.setEnabled(False)
        action_row.addWidget(self.startBtn)
        action_row.addWidget(self.cancelBtn)
        side.addLayout(action_row)
        side.addStretch(1)
        control_grid.addWidget(self.preview, 1, 0)
        control_grid.addWidget(panel, 1, 1)
        root.addLayout(control_grid, 0)

        # 结果表
        result_head = QHBoxLayout()
        result_head.addWidget(BodyLabel("识别结果（可双击修改文本 / 删除行）", self), 1)
        self.deleteBtn = PushButton(FIF.DELETE, "删除选中行", self)
        self.deleteBtn.clicked.connect(self._delete_selected)
        self.toSubtitleBtn = PushButton(FIF.EDIT, "送入字幕优化 / 翻译", self)
        self.toSubtitleBtn.clicked.connect(self._on_send_to_subtitle)
        self.exportBtn = PushButton(FIF.SAVE, "另存 / 导出字幕", self)
        self.exportBtn.clicked.connect(self._on_export)
        result_head.addWidget(self.deleteBtn)
        result_head.addWidget(self.toSubtitleBtn)
        result_head.addWidget(self.exportBtn)
        root.addLayout(result_head)

        self.table = TableWidget(self)
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["开始", "结束", "文本"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.setColumnWidth(0, 100)
        self.table.setColumnWidth(1, 100)
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(10)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
        )
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setMinimumHeight(560)
        root.addWidget(self.table, 1)
        self.exportBtn.setEnabled(False)
        self.deleteBtn.setEnabled(False)
        self.toSubtitleBtn.setEnabled(False)

    # ------------------------------------------------------------------ 状态
    def _set_roi_controls_enabled(self, enabled: bool) -> None:
        for spin in self.roi_spins:
            spin.setEnabled(enabled)
        self.autoRegionBtn.setEnabled(enabled and not self._busy)
        self.resetRoiBtn.setEnabled(enabled and not self._busy)
        self.startBtn.setEnabled(enabled and not self._busy)

    def _current_roi(self) -> tuple[int, int, int, int]:
        values = [spin.value() for spin in self.roi_spins]
        return values[0], values[1], values[2], values[3]

    def _set_roi(self, roi: tuple[int, int, int, int], manual: bool = False) -> None:
        self._updating_roi = True
        try:
            x, y, w, h = roi
            x = max(0, min(x, max(0, self._width - 1)))
            y = max(0, min(y, max(0, self._height - 1)))
            w = max(1, min(w, self._width - x)) if self._width else max(1, w)
            h = max(1, min(h, self._height - y)) if self._height else max(1, h)
            for spin, value in zip(self.roi_spins, (x, y, w, h)):
                spin.setValue(int(value))
            self._roi_manual = manual
            self.preview.set_roi((int(x), int(y), int(w), int(h)))
        finally:
            self._updating_roi = False

    def _on_roi_spin_changed(self, _value: int) -> None:
        if self._updating_roi:
            return
        self._roi_manual = True
        self._font_height = None
        roi = self._current_roi()
        if roi[2] > 0 and roi[3] > 0:
            self.preview.set_roi(roi)

    def _reset_default_roi(self) -> None:
        if not self._video_path or self._width <= 0:
            return
        self._set_roi(default_bottom_roi(self._width, self._height), manual=False)
        self._font_height = None
        self.statusLabel.setText("已重置为底部默认字幕区域")

    def _selected_mode(self) -> RecognizeMode:
        return [RecognizeMode.FAST, RecognizeMode.STANDARD, RecognizeMode.ACCURATE][
            max(0, self.modeCombo.currentIndex())
        ]

    def _selected_device(self) -> str:
        return "cpu" if self.deviceCombo.currentIndex() == 1 else "gpu:0"

    def _selected_lang(self) -> str:
        index = max(0, min(self.langCombo.currentIndex(), len(OCR_LANGUAGES) - 1))
        return OCR_LANGUAGES[index]

    def _selected_workers(self) -> int:
        return 2 if self.workersCombo.currentIndex() == 1 else 1

    def _on_workers_changed(self, _index: int) -> None:
        try:
            cfg.set(cfg.paddleOcrWorkers, self._selected_workers())
        except Exception:
            pass

    def _update_service_label(self) -> None:
        cfg_dir = str(cfg.paddleOcrDir.value or "").strip()
        home = str(resolve_paddle_ocr_home(cfg_dir or None))
        problem = paddle_ocr_ready(cfg_dir or None)
        self.ocrDirEdit.setText(home)
        self.ocrDirEdit.setToolTip(home)
        if problem:
            self.serviceLabel.setText("OCR 服务（不可用）")
            self.serviceLabel.setToolTip(problem)
        else:
            self.serviceLabel.setText("OCR 服务：")
            self.serviceLabel.setToolTip("")

    def _on_pick_ocr_dir(self) -> None:
        if self._busy:
            return
        cfg_dir = str(cfg.paddleOcrDir.value or "").strip()
        start_dir = str(resolve_paddle_ocr_home(cfg_dir or None))
        folder = QFileDialog.getExistingDirectory(
            self, "选择 Paddle-OCR 项目目录", start_dir
        )
        if not folder:
            return
        root = Path(folder)
        python_rel = (
            Path(".venv/Scripts/python.exe")
            if os.name == "nt"
            else Path(".venv/bin/python")
        )
        if not (root / "bridge.py").is_file() or not (root / python_rel).is_file():
            InfoBar.warning(
                title="目录不可用",
                content="请选择包含 bridge.py 和 .venv 虚拟环境的 Paddle-OCR 项目目录",
                duration=4000,
                parent=self,
            )
            return
        folder = str(root.resolve())
        if str(cfg.paddleOcrDir.value or "").strip() != folder:
            cfg.set(cfg.paddleOcrDir, folder)
        self._close_engine()
        self._update_service_label()
        InfoBar.success(
            title="已更新",
            content=f"OCR 项目目录：{folder}",
            duration=2500,
            parent=self,
        )

    def _on_progress_ui(self, pct, message: Optional[str] = None) -> None:
        value = max(0, min(100, int(pct)))
        self.progressBar.setValue(value)
        if self._busy:
            self.startBtn.setText(f"提取中 {value}%")
        if message:
            self.statusLabel.setText(message)

    def _on_service_changed(self, _index: int) -> None:
        self._close_engine()
        try:
            cfg.set(cfg.paddleOcrDevice, self._selected_device())
            cfg.set(cfg.paddleOcrLang, self._selected_lang())
        except Exception:
            pass
        self._update_service_label()

    # ------------------------------------------------------------------ 引擎/线程
    def _ensure_engines(self, count: int = 1):
        cfg_dir = str(cfg.paddleOcrDir.value or "").strip() or None
        device = self._selected_device()
        lang = self._selected_lang()
        key = (cfg_dir, device, lang)
        if not self._engines or self._engine_key != key:
            self._close_engine()
            problem = paddle_ocr_ready(cfg_dir)
            if problem:
                raise RuntimeError(problem)
            self._engine_key = key
        while len(self._engines) < count:
            self._engines.append(
                create_paddle_ocr_engine(home=cfg_dir, device=device, lang=lang)
            )
        return list(self._engines[:count])

    def _ensure_engine(self):
        return self._ensure_engines(1)[0]

    def _close_engine(self) -> None:
        engines = self._engines
        self._engines = []
        self._engine_key = None
        for engine in engines:
            try:
                engine.close()
            except Exception:
                pass

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.startBtn.setText("提取中 0%" if busy else "开始提取")
        self.pickBtn.setEnabled(not busy)
        self.ocrDirBtn.setEnabled(not busy)
        self.modeCombo.setEnabled(not busy)
        self.deviceCombo.setEnabled(not busy)
        self.langCombo.setEnabled(not busy)
        self.workersCombo.setEnabled(not busy)
        self.startBtn.setEnabled(not busy and bool(self._video_path))
        self.cancelBtn.setEnabled(busy and self._extract_thread is not None)
        self.toSubtitleBtn.setEnabled(not busy and self.table.rowCount() > 0)
        for spin in self.roi_spins:
            spin.setEnabled(not busy and bool(self._video_path))
        self.autoRegionBtn.setEnabled(not busy and bool(self._video_path))
        self.resetRoiBtn.setEnabled(not busy and bool(self._video_path))

    def _on_pick_file(self) -> None:
        if self._busy:
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择视频",
            self._video_path or "",
            "视频文件 (*.mp4 *.mkv *.mov *.avi *.webm *.flv *.m4v *.ts);;所有文件 (*)",
        )
        if path:
            self._load_video(path)

    def _load_video(self, path: str) -> None:
        if not Path(path).is_file():
            return
        # 切换视频前先把上一次的结果/修改落盘，避免丢失
        self._flush_autosave()
        self._autosave_timer.stop()
        self._auto_saved_path = None
        self._table_dirty = False
        self._video_path = str(Path(path).resolve())
        self.fileEdit.setText(self._video_path)
        self.preview.clear()
        self.table.setRowCount(0)
        self.exportBtn.setEnabled(False)
        self.deleteBtn.setEnabled(False)
        self.toSubtitleBtn.setEnabled(False)
        self._width = self._height = 0
        self._duration = 0.0
        self._roi_manual = False
        self._font_height = None
        self._close_engine()
        self._set_roi_controls_enabled(False)
        self._set_busy(True)
        self.startBtn.setEnabled(False)
        self.statusLabel.setText("正在读取视频信息...")
        self.progressBar.setValue(0)
        self._prepare_thread = HardsubPrepareThread(self._video_path, self)
        self._prepare_thread.ready.connect(self._on_video_ready)
        self._prepare_thread.error.connect(self._on_prepare_error)
        self._prepare_thread.finished.connect(self._on_prepare_finished)
        self._prepare_thread.start()

    def _on_video_ready(
        self, width: int, height: int, duration: float, frame
    ) -> None:
        self._width, self._height, self._duration = width, height, duration
        self.preview.set_frame(_to_pixmap(frame), width, height)
        self._set_roi(default_bottom_roi(width, height), manual=False)
        self._set_roi_controls_enabled(True)
        self.statusLabel.setText(
            f"视频 {width}×{height}，时长 {int(duration // 60):02d}:{int(duration % 60):02d}。"
            "可自动检测字幕区，或直接开始提取。"
        )

    def _on_prepare_error(self, message: str) -> None:
        self.statusLabel.setText(f"读取视频失败：{message}")
        InfoBar.error(
            title="读取失败",
            content=message,
            position=InfoBarPosition.TOP,
            duration=5000,
            parent=self,
        )

    def _on_prepare_finished(self) -> None:
        self._prepare_thread = None
        self._set_busy(False)

    def _on_auto_region(self) -> None:
        if self._busy or not self._video_path:
            return
        try:
            engine = self._ensure_engine()
        except Exception as exc:  # noqa: BLE001
            self._show_error("OCR 服务不可用", str(exc))
            return
        self._set_busy(True)
        self.statusLabel.setText("正在检测字幕区域...")
        self.progressBar.setValue(0)
        self._region_thread = HardsubRegionThread(self._video_path, engine, 20, self)
        self._region_thread.progress.connect(
            lambda pct, _msg: self._on_progress_ui(pct)
        )
        self._region_thread.detected.connect(self._on_region_detected)
        self._region_thread.error.connect(self._on_region_error)
        self._region_thread.finished.connect(self._on_region_finished)
        self._region_thread.start()

    def _on_region_detected(self, result) -> None:
        if result is None:
            self._font_height = None
            self.statusLabel.setText("未自动识别到字幕区域，将使用当前区域（可手动调整）")
            return
        self._font_height = float(result.font_height)
        self._set_roi(tuple(result.roi), manual=False)
        self.statusLabel.setText(f"已识别字幕区域：{tuple(result.roi)}")

    def _on_region_error(self, message: str) -> None:
        self.statusLabel.setText(f"自动检测失败：{message}")
        self._show_error("自动检测失败", message)

    def _on_region_finished(self) -> None:
        self._region_thread = None
        self._set_busy(False)

    def _on_start(self) -> None:
        if self._busy or not self._video_path or self._width <= 0 or self._height <= 0:
            return
        roi = self._current_roi()
        x, y, w, h = roi
        if (
            w <= 0
            or h <= 0
            or x < 0
            or y < 0
            or x + w > self._width
            or y + h > self._height
        ):
            self._show_error(
                "字幕区域无效",
                f"ROI 需位于视频画面 {self._width}×{self._height} 内，且宽高大于 0",
            )
            return
        try:
            workers = self._selected_workers()
            engines = self._ensure_engines(workers)
        except Exception as exc:  # noqa: BLE001
            self._show_error("OCR 服务不可用", str(exc))
            return
        mode = self._selected_mode()
        config = HardsubConfig.from_mode(
            self._video_path,
            mode=mode,
            sample_interval=mode_interval(mode),
            roi=roi,
            roi_is_manual=self._roi_manual,
            font_height=None if self._roi_manual else self._font_height,
        )
        self.table.setRowCount(0)
        self.exportBtn.setEnabled(False)
        self.deleteBtn.setEnabled(False)
        self.toSubtitleBtn.setEnabled(False)
        self.progressBar.setValue(0)
        self.statusLabel.setText(
            f"正在提取硬字幕（{mode.value}，{config.sample_interval:.2f}s/帧）..."
        )
        self._set_busy(True)
        self._extract_thread = HardsubExtractThread(config, engines, self)
        self._extract_thread.progress.connect(self._on_progress_ui)
        self._extract_thread.cue_ready.connect(self._append_cue)
        self._extract_thread.result_ready.connect(self._on_extract_result)
        self._extract_thread.error.connect(self._on_extract_error)
        self._extract_thread.finished.connect(self._on_extract_finished)
        self._extract_thread.start()

    def _on_cancel(self) -> None:
        if self._extract_thread is not None:
            self._extract_thread.cancel()
            self.cancelBtn.setEnabled(False)
            self.statusLabel.setText("正在取消，保留已识别的字幕...")

    def _append_cue(self, cue) -> None:
        self._loading_cues = True
        try:
            row = self.table.rowCount()
            self.table.insertRow(row)
            start_item = QTableWidgetItem(_fmt_ts(int(round(cue.start * 1000))))
            end_item = QTableWidgetItem(_fmt_ts(int(round(cue.end * 1000))))
            for item in (start_item, end_item):
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row, 0, start_item)
            self.table.setItem(row, 1, end_item)
            self.table.setItem(row, 2, QTableWidgetItem(cue.text))
            self.table.scrollToBottom()
        finally:
            self._loading_cues = False

    def _default_output_path(self) -> Optional[str]:
        if not self._video_path:
            return None
        stem = Path(self._video_path).stem
        return str(Path(self._video_path).with_name(f"{stem}.hardsub.srt"))

    def _save_table_to(self, path: str) -> int:
        data = self._collect_data()
        if not data.has_data():
            return 0
        data.save(path)
        return len(data)

    def _auto_save_default(self, show_info: bool = True) -> bool:
        """提取完成后自动保存到原视频目录，用户仍可继续编辑或另存导出。"""
        path = self._default_output_path()
        if not path:
            return False
        try:
            count = self._save_table_to(path)
        except Exception as exc:  # noqa: BLE001
            self._show_error("自动保存失败", f"{path}\n{exc}")
            return False
        if count <= 0:
            return False
        self._auto_saved_path = path
        self._table_dirty = False
        if show_info:
            InfoBar.success(
                title="已自动保存",
                content=f"{count} 条字幕已保存到原视频目录：{path}",
                position=InfoBarPosition.TOP,
                duration=3500,
                parent=self,
            )
        return True

    def _on_table_item_changed(self, _item) -> None:
        if self._loading_cues:
            return
        self._table_dirty = True
        if self._auto_saved_path and not self._busy:
            self._autosave_timer.start()

    def _on_autosave_timeout(self) -> None:
        self._flush_autosave()

    def _flush_autosave(self, force: bool = False) -> None:
        """把当前表格的修改写回已自动保存的文件（用于编辑后防抖保存/关闭前）。"""
        if self._autosave_timer.isActive():
            self._autosave_timer.stop()
        path = self._auto_saved_path
        if not path or not self._table_dirty or (self._busy and not force):
            return
        try:
            count = self._save_table_to(path)
        except Exception as exc:  # noqa: BLE001
            self.statusLabel.setText(f"自动保存修改失败：{exc}")
            return
        if count > 0:
            self._table_dirty = False
            self.statusLabel.setText(
                f"已自动保存修改（{count} 条）：{path}。可继续编辑或另存导出。"
            )

    def _on_extract_result(self, data) -> None:
        count = self.table.rowCount()
        if count > 0:
            self.exportBtn.setEnabled(True)
            self.deleteBtn.setEnabled(True)
            self.toSubtitleBtn.setEnabled(True)
            self.progressBar.setValue(100)
            saved = self._auto_save_default(show_info=True)
            if saved:
                self.statusLabel.setText(
                    f"提取完成，共 {count} 条字幕，已自动保存到 {self._auto_saved_path}；"
                    "可继续修改或另存导出。"
                )
            else:
                self.statusLabel.setText(
                    f"提取完成，共 {count} 条字幕，但自动保存失败；请点击“另存 / 导出字幕”。"
                )
        else:
            self.exportBtn.setEnabled(False)
            self.deleteBtn.setEnabled(False)
            self.toSubtitleBtn.setEnabled(False)
            self.statusLabel.setText("未识别到字幕，请检查字幕区域或尝试“精确”模式")

    def _on_extract_error(self, message: str) -> None:
        self.statusLabel.setText(f"提取失败：{message}")
        self._show_error("提取失败", message)
        if self.table.rowCount() > 0:
            self.exportBtn.setEnabled(True)
            self.deleteBtn.setEnabled(True)
            self.toSubtitleBtn.setEnabled(True)

    def _on_extract_finished(self) -> None:
        self._extract_thread = None
        # 提取结束后释放 OCR 服务，避免长期占用约 1GB+ 显存影响后续 ASR
        self._close_engine()
        self._set_busy(False)
        if self.table.rowCount() > 0:
            self.exportBtn.setEnabled(True)
            self.deleteBtn.setEnabled(True)
            self.toSubtitleBtn.setEnabled(True)

    def _delete_selected(self) -> None:
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()}, reverse=True)
        self._loading_cues = True
        try:
            for row in rows:
                self.table.removeRow(row)
        finally:
            self._loading_cues = False
        has_rows = self.table.rowCount() > 0
        self.exportBtn.setEnabled(has_rows)
        self.deleteBtn.setEnabled(has_rows)
        self.toSubtitleBtn.setEnabled(has_rows)
        self.progressBar.setValue(100 if has_rows else 0)
        if rows and has_rows:
            self._table_dirty = True
            if self._auto_saved_path:
                self._autosave_timer.start()

    def _collect_data(self) -> ASRData:
        segments: list[ASRDataSeg] = []
        for row in range(self.table.rowCount()):
            text_item = self.table.item(row, 2)
            text = text_item.text().strip() if text_item else ""
            if not text:
                continue
            start_text = self.table.item(row, 0).text()
            end_text = self.table.item(row, 1).text()
            start_ms = self._parse_ts(start_text)
            end_ms = self._parse_ts(end_text)
            if start_ms is None or end_ms is None or end_ms <= start_ms:
                continue
            segments.append(ASRDataSeg(text, start_ms, end_ms))
        return ASRData(segments)

    @staticmethod
    def _parse_ts(text: str) -> Optional[int]:
        parts = text.strip().split(":")
        try:
            if len(parts) == 2:
                return int(round((int(parts[0]) * 60 + float(parts[1])) * 1000))
            return int(round(float(text.strip()) * 1000))
        except ValueError:
            return None

    def _on_send_to_subtitle(self) -> None:
        if self._busy or not self._video_path:
            return
        data = self._collect_data()
        if not data.has_data():
            self._show_error("没有可处理的字幕", "请先提取字幕，或修正空文本/时间")
            return
        path = self._auto_saved_path
        if path:
            self._table_dirty = True
            self._flush_autosave()
        else:
            saved = self._auto_save_default(show_info=False)
            path = self._auto_saved_path if saved else None
        if not path or not Path(path).is_file():
            self._show_error("保存字幕失败", "无法写入字幕文件，请先点击“另存 / 导出字幕”")
            return
        self.send_to_subtitle.emit(path, self._video_path)

    def _on_export(self) -> None:
        if not self._video_path:
            return
        data = self._collect_data()
        if not data.has_data():
            self._show_error("没有可导出的字幕", "请先提取字幕，或修正空文本/时间")
            return
        stem = Path(self._video_path).stem
        default_path = self._auto_saved_path or str(
            Path(self._video_path).with_name(f"{stem}.hardsub.srt")
        )
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出字幕",
            default_path,
            "SRT 字幕 (*.srt);;ASS 字幕 (*.ass);;VTT 字幕 (*.vtt);;纯文本 (*.txt)",
        )
        if not path:
            return
        if not Path(path).suffix:
            path += ".srt"
        try:
            data.save(path)
        except Exception as exc:  # noqa: BLE001
            self._show_error("导出失败", str(exc))
            return
        self._table_dirty = False
        InfoBar.success(
            title="导出成功",
            content=f"已保存 {len(data)} 条字幕：{path}",
            position=InfoBarPosition.TOP,
            duration=3000,
            parent=self,
        )

    def _show_error(self, title: str, message: str) -> None:
        InfoBar.error(
            title=title,
            content=message,
            position=InfoBarPosition.TOP,
            duration=6000,
            parent=self,
        )

    # ------------------------------------------------------------------ 拖放/关闭
    def dragEnterEvent(self, event) -> None:
        if self._busy:
            return
        urls = event.mimeData().urls()
        if urls and Path(urls[0].toLocalFile()).suffix.lower() in _VIDEO_EXTS:
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        urls = event.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            if Path(path).suffix.lower() in _VIDEO_EXTS:
                self._load_video(path)
                event.acceptProposedAction()

    def showEvent(self, event) -> None:
        # 设置页修改 Paddle-OCR 目录后，回到本页刷新显示
        if not self._busy:
            self._update_service_label()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        # 切到别的页面时释放 OCR 进程与显存（提取进行中则由线程结束后释放）
        if not self._busy:
            self._close_engine()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        if self._extract_thread is not None:
            self._extract_thread.cancel()
            self._extract_thread.wait(2000)
        for thread in (self._region_thread, self._prepare_thread):
            if thread is not None:
                thread.wait(2000)
        # 若已经产生字幕但还没落盘（例如中途关闭），补一次默认保存
        if self._video_path and self.table.rowCount() > 0:
            if not self._auto_saved_path:
                self._auto_save_default(show_info=False)
            else:
                self._table_dirty = True
                self._flush_autosave(force=True)
        self._close_engine()
        super().closeEvent(event)
