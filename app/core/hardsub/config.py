"""硬字幕提取配置与预设（无 PyQt，CLI/GUI 共用）。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Optional


class RecognizeMode(str, Enum):
    """识别模式：只调整抽帧密度（PP-OCRv6 模型固定）。"""

    FAST = "fast"
    STANDARD = "standard"
    ACCURATE = "accurate"


# 模式 → 抽帧间隔秒。间隔越小时间轴越准但越慢。
_PRESETS: dict[RecognizeMode, float] = {
    RecognizeMode.FAST: 0.5,
    RecognizeMode.STANDARD: 0.3,
    RecognizeMode.ACCURATE: 0.2,
}


def mode_interval(mode: RecognizeMode) -> float:
    return _PRESETS.get(mode, _PRESETS[RecognizeMode.STANDARD])


# ROI：原始分辨率像素 (x, y, w, h)
Roi = tuple[int, int, int, int]


@dataclass
class HardsubConfig:
    """一次硬字幕提取的完整参数。"""

    video_path: str
    roi: Optional[Roi] = None
    roi_is_manual: bool = False

    # 抽帧
    sample_interval: float = 0.3

    # 字幕区变化检测（只在变化点 OCR）
    similar_pixel_threshold: int = 25
    change_area_ratio: float = 0.006
    blank_area_ratio: float = 0.0018

    # 去重合并
    text_sim_threshold: int = 70
    conf_threshold: float = 0.6
    min_duration: float = 0.3

    # 段水平中心偏移 ≤ 此比例才保留
    center_tolerance: float = 0.34

    # 自动区域检测采样
    region_sample_count: int = 20
    font_height: Optional[float] = None

    @property
    def merge_gap(self) -> float:
        return self.sample_interval * 2.0

    @classmethod
    def from_mode(
        cls, video_path: str, mode: RecognizeMode = RecognizeMode.STANDARD, **kwargs
    ) -> "HardsubConfig":
        cfg = cls(video_path=video_path, sample_interval=mode_interval(mode))
        return replace(cfg, **kwargs) if kwargs else cfg


@dataclass
class HardsubProgress:
    current_time: float
    duration: float
    cue_count: int
    ocr_calls: int = field(default=0)

    @property
    def percent(self) -> int:
        if self.duration <= 0:
            return 0
        return max(0, min(100, int(self.current_time / self.duration * 100)))
