"""硬字幕提取：抽帧 → 变化检测 → 变化点 OCR → 去重合并 → ASRData。"""

from .config import HardsubConfig, HardsubProgress, RecognizeMode, mode_interval
from .pipeline import HardsubCue, cues_to_asrdata, extract_hardsub
from .region import RegionResult, detect_subtitle_region

__all__ = [
    "HardsubConfig",
    "HardsubCue",
    "HardsubProgress",
    "RecognizeMode",
    "RegionResult",
    "cues_to_asrdata",
    "detect_subtitle_region",
    "extract_hardsub",
    "mode_interval",
]
