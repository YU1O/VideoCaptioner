"""字幕配音。"""

from .models import (
    DubbingConfig,
    DubbingProvider,
    DubbingResult,
    DubbingSegment,
    DubbingTask,
    SpeakerProfile,
)
from .pipeline import DubbingPipeline
from .settings import (
    active_llm_settings,
    build_dubbing_config,
    normalize_dubbing_provider,
)
from .subtitle_parser import load_dubbing_segments, split_speaker

__all__ = [
    "DubbingConfig",
    "DubbingPipeline",
    "DubbingProvider",
    "DubbingResult",
    "DubbingSegment",
    "DubbingTask",
    "SpeakerProfile",
    "active_llm_settings",
    "build_dubbing_config",
    "load_dubbing_segments",
    "normalize_dubbing_provider",
    "split_speaker",
]
