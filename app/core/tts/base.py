"""TTS 提供商的公共接口。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class SpeechProviderConfig:
    provider: str
    voice: str = ""
    response_format: str = "mp3"
    sample_rate: int = 32000
    speed: float = 1.0
    gain: float = 0.0
    timeout: int = 90
    style_prompt: str = ""
    # 云端提供商
    api_key: str = ""
    base_url: str = ""
    model: str = ""
    # 本地 IndexTTS
    index_tts_home: str = ""
    index_tts_model_version: str = "2.5"
    index_tts_language: str = "auto"
    index_tts_device: str = "auto"


@dataclass
class SynthesisRequest:
    text: str
    output_path: str
    voice: str | None = None
    style_prompt: str | None = None
    clone_audio_path: str | None = None
    clone_audio_text: str | None = None
    language: str | None = None


@dataclass
class SynthesisResult:
    output_path: str
    voice: str
    format: str
    provider_metadata: dict[str, Any] = field(default_factory=dict)


class SpeechSynthesizer(Protocol):
    config: SpeechProviderConfig

    def synthesize(self, request: SynthesisRequest) -> SynthesisResult:
        ...
