"""字幕配音的数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Optional

DubbingProvider = Literal["edge", "index_tts", "siliconflow", "gemini", "openai"]
FitMode = Literal["none", "tempo"]


@dataclass
class SpeakerProfile:
    """一个说话人的声线设置。"""

    name: str
    voice: Optional[str] = None
    clone_audio_path: Optional[str] = None
    clone_audio_text: Optional[str] = None
    style_prompt: Optional[str] = None

    def __post_init__(self):
        self.name = (self.name or "default").strip() or "default"
        self.voice = self.voice.strip() if self.voice else self.voice
        self.clone_audio_path = (
            self.clone_audio_path.strip()
            if self.clone_audio_path
            else self.clone_audio_path
        )
        self.clone_audio_text = (
            self.clone_audio_text.strip()
            if self.clone_audio_text
            else self.clone_audio_text
        )
        self.style_prompt = (
            self.style_prompt.strip() if self.style_prompt else self.style_prompt
        )


@dataclass
class DubbingSegment:
    """一句待合成并放回时间轴的台词。"""

    index: int
    start_ms: int
    end_ms: int
    text: str
    speaker: str = "default"
    voice: Optional[str] = None
    style_prompt: Optional[str] = None
    clone_audio_path: Optional[str] = None
    clone_audio_text: Optional[str] = None
    synthesized_path: str = ""
    fitted_path: str = ""
    synthesized_duration_ms: int = 0
    fitted_duration_ms: int = 0
    rewritten_text: Optional[str] = None
    speed_factor: float = 1.0
    warning: Optional[str] = None

    @property
    def target_duration_ms(self) -> int:
        return max(0, self.end_ms - self.start_ms)

    @property
    def text_for_tts(self) -> str:
        return self.rewritten_text or self.text


@dataclass
class DubbingConfig:
    """一次配音任务的运行配置。"""

    provider: DubbingProvider = "edge"
    voice: str = ""
    # 云端提供商（SiliconFlow / Gemini / OpenAI 兼容接口）
    api_key: str = ""
    base_url: str = ""
    model: str = ""
    response_format: Literal["mp3", "opus", "aac", "flac", "wav", "pcm"] = "mp3"
    sample_rate: int = 32000
    speed: float = 1.0
    gain: float = 0.0
    timeout: int = 90
    use_cache: bool = True
    tts_workers: int = 4
    speaker_profiles: dict[str, SpeakerProfile] = field(default_factory=dict)
    style_prompt: str = ""
    fit_mode: FitMode = "tempo"
    max_speed: float = 1.4
    stretch_to_fit: bool = False
    min_speed: float = 1.0
    target_padding_ms: int = 80
    rewrite_too_long: bool = False
    rewrite_threshold: float = 1.15
    llm_api_key: str = ""
    llm_api_base: str = ""
    llm_model: str = ""
    mix_original_audio: bool = False
    duck_original_audio: bool = False
    original_audio_volume: float = 0.25
    dubbed_audio_volume: float = 1.0
    # 本地 IndexTTS（克隆）配置
    index_tts_home: str = ""
    index_tts_model_version: Literal["2.5", "2"] = "2.5"
    index_tts_language: str = "auto"
    index_tts_device: str = "auto"

    def __post_init__(self):
        self.voice = (self.voice or "").strip()
        self.api_key = (self.api_key or "").strip()
        self.base_url = (self.base_url or "").strip()
        self.model = (self.model or "").strip()
        self.style_prompt = (self.style_prompt or "").strip()
        self.llm_api_key = (self.llm_api_key or "").strip()
        self.llm_api_base = (self.llm_api_base or "").strip()
        self.llm_model = (self.llm_model or "").strip()
        self.index_tts_home = (self.index_tts_home or "").strip()
        self.index_tts_language = (self.index_tts_language or "auto").strip()


@dataclass
class DubbingResult:
    """一次配音任务的产物与分段报告。"""

    audio_path: Path
    video_path: Optional[Path]
    segments: list[DubbingSegment]
    duration_ms: int
    warnings: list[str] = field(default_factory=list)
    report_path: Optional[Path] = None


@dataclass
class DubbingTask:
    """GUI 线程使用的配音任务描述。"""

    subtitle_path: str
    video_path: Optional[str] = None
    audio_output_path: str = ""
    video_output_path: Optional[str] = None
    config: DubbingConfig = field(default_factory=DubbingConfig)
    text_track: str = "auto"
    text_content: Optional[str] = None
    result: Optional[DubbingResult] = None
