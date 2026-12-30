"""TTS 提供商注册与工厂。"""

from .base import (
    SpeechProviderConfig,
    SpeechSynthesizer,
    SynthesisRequest,
    SynthesisResult,
)
from .edge import EDGE_VOICES, EDGE_VOICE_IDS, EdgeTTSSynthesizer
from .index_tts import (
    IndexTTSBridge,
    IndexTTSSynthesizer,
    get_index_tts_bridge,
    index_tts_ready,
    resolve_index_tts_language,
    resolve_index_tts_runtime,
)

TTS_PROVIDER_LABELS = {
    "edge": "Edge 免费配音",
    "index_tts": "本地 IndexTTS（克隆）",
}


def create_speech_synthesizer(config: SpeechProviderConfig) -> SpeechSynthesizer:
    if config.provider == "edge":
        return EdgeTTSSynthesizer(config)
    if config.provider == "index_tts":
        return IndexTTSSynthesizer(config)
    raise ValueError(f"不支持的配音提供商：{config.provider}")


__all__ = [
    "EDGE_VOICES",
    "EDGE_VOICE_IDS",
    "EdgeTTSSynthesizer",
    "IndexTTSBridge",
    "IndexTTSSynthesizer",
    "SpeechProviderConfig",
    "SpeechSynthesizer",
    "SynthesisRequest",
    "SynthesisResult",
    "TTS_PROVIDER_LABELS",
    "create_speech_synthesizer",
    "get_index_tts_bridge",
    "index_tts_ready",
    "resolve_index_tts_language",
    "resolve_index_tts_runtime",
]
