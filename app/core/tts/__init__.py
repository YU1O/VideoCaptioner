"""TTS 提供商注册与工厂。"""

from .base import (
    SpeechProviderConfig,
    SpeechSynthesizer,
    SynthesisRequest,
    SynthesisResult,
)
from .edge import EDGE_VOICES, EDGE_VOICE_IDS, EdgeTTSSynthesizer
from .gemini import (
    GEMINI_DEFAULT_BASE,
    GEMINI_DEFAULT_VOICE,
    GEMINI_MODEL,
    GEMINI_VOICES,
    GEMINI_VOICE_NAMES,
    GeminiTTSSynthesizer,
    list_gemini_voices,
    normalize_gemini_voice,
)
from .index_tts import (
    IndexTTSBridge,
    IndexTTSSynthesizer,
    get_index_tts_bridge,
    index_tts_ready,
    resolve_index_tts_language,
    resolve_index_tts_runtime,
)
from .openai_tts import (
    OPENAI_TTS_DEFAULT_BASE,
    OPENAI_TTS_DEFAULT_MODEL,
    OPENAI_TTS_DEFAULT_VOICE,
    OPENAI_TTS_VOICE_IDS,
    OPENAI_TTS_VOICES,
    OpenAITTSSynthesizer,
)
from .siliconflow import (
    SILICONFLOW_DEFAULT_BASE,
    SILICONFLOW_DEFAULT_VOICE,
    SILICONFLOW_MODEL,
    SILICONFLOW_VOICES,
    SILICONFLOW_VOICE_IDS,
    SiliconFlowTTSSynthesizer,
    VoiceCloneManager,
    is_valid_siliconflow_voice,
    list_siliconflow_voices,
    normalize_siliconflow_voice,
)

TTS_PROVIDER_LABELS = {
    "edge": "Edge 免费配音",
    "index_tts": "IndexTTS",
    "siliconflow": "SiliconFlow CosyVoice",
    "gemini": "Google Gemini TTS",
    "openai": "OpenAI 兼容 TTS",
}


def create_speech_synthesizer(config: SpeechProviderConfig) -> SpeechSynthesizer:
    if config.provider == "edge":
        return EdgeTTSSynthesizer(config)
    if config.provider == "index_tts":
        return IndexTTSSynthesizer(config)
    if config.provider == "siliconflow":
        return SiliconFlowTTSSynthesizer(config)
    if config.provider == "gemini":
        return GeminiTTSSynthesizer(config)
    if config.provider == "openai":
        return OpenAITTSSynthesizer(config)
    raise ValueError(f"不支持的配音提供商：{config.provider}")


__all__ = [
    "EDGE_VOICES",
    "EDGE_VOICE_IDS",
    "EdgeTTSSynthesizer",
    "GEMINI_DEFAULT_BASE",
    "GEMINI_DEFAULT_VOICE",
    "GEMINI_MODEL",
    "GEMINI_VOICES",
    "GEMINI_VOICE_NAMES",
    "GeminiTTSSynthesizer",
    "IndexTTSBridge",
    "IndexTTSSynthesizer",
    "OPENAI_TTS_DEFAULT_BASE",
    "OPENAI_TTS_DEFAULT_MODEL",
    "OPENAI_TTS_DEFAULT_VOICE",
    "OPENAI_TTS_VOICE_IDS",
    "OPENAI_TTS_VOICES",
    "OpenAITTSSynthesizer",
    "SILICONFLOW_DEFAULT_BASE",
    "SILICONFLOW_DEFAULT_VOICE",
    "SILICONFLOW_MODEL",
    "SILICONFLOW_VOICES",
    "SILICONFLOW_VOICE_IDS",
    "SiliconFlowTTSSynthesizer",
    "SpeechProviderConfig",
    "SpeechSynthesizer",
    "SynthesisRequest",
    "SynthesisResult",
    "TTS_PROVIDER_LABELS",
    "VoiceCloneManager",
    "create_speech_synthesizer",
    "get_index_tts_bridge",
    "index_tts_ready",
    "is_valid_siliconflow_voice",
    "list_gemini_voices",
    "list_siliconflow_voices",
    "normalize_gemini_voice",
    "normalize_siliconflow_voice",
    "resolve_index_tts_language",
    "resolve_index_tts_runtime",
]
