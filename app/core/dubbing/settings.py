"""把应用设置转换成配音管线配置。"""

from __future__ import annotations

import json
import os
from typing import Any, Optional

from app.core.entities import LLMServiceEnum
from app.core.tts import (
    GEMINI_DEFAULT_BASE,
    GEMINI_DEFAULT_VOICE,
    GEMINI_MODEL,
    GEMINI_VOICE_NAMES,
    OPENAI_TTS_DEFAULT_BASE,
    OPENAI_TTS_DEFAULT_MODEL,
    OPENAI_TTS_DEFAULT_VOICE,
    SILICONFLOW_DEFAULT_BASE,
    SILICONFLOW_DEFAULT_VOICE,
    SILICONFLOW_MODEL,
    normalize_gemini_voice,
    normalize_siliconflow_voice,
)

from .models import DubbingConfig, SpeakerProfile

_PROVIDERS = ("edge", "index_tts", "siliconflow", "gemini", "openai")


def _value(cfg, name: str, default=None):
    item = getattr(cfg, name, None)
    if item is None:
        return default
    return getattr(item, "value", item)


def normalize_dubbing_provider(value: str) -> str:
    text = str(value or "edge").strip().lower()
    if text in ("index-tts", "index_tts", "indextts", "index"):
        return "index_tts"
    if text in ("edge", "edge-tts", "edge_tts"):
        return "edge"
    if text in ("siliconflow", "silicon-flow", "silicon_flow", "sf", "cosyvoice"):
        return "siliconflow"
    if text in ("gemini", "google", "google-gemini", "geminitts"):
        return "gemini"
    if text in (
        "openai",
        "openai-tts",
        "openai_tts",
        "openai-compatible",
        "openai_compatible",
        "compatible",
    ):
        return "openai"
    raise ValueError(f"不支持的配音提供商：{value}")


def active_llm_settings(cfg) -> tuple[str, str, str]:
    """返回当前 LLM 服务的 (api_base, api_key, model)。"""
    service = _value(cfg, "llm_service")
    mapping = {
        LLMServiceEnum.OPENAI: ("openai_api_base", "openai_api_key", "openai_model"),
        LLMServiceEnum.SILICON_CLOUD: (
            "silicon_cloud_api_base",
            "silicon_cloud_api_key",
            "silicon_cloud_model",
        ),
        LLMServiceEnum.DEEPSEEK: (
            "deepseek_api_base",
            "deepseek_api_key",
            "deepseek_model",
        ),
        LLMServiceEnum.OLLAMA: ("ollama_api_base", "ollama_api_key", "ollama_model"),
        LLMServiceEnum.LM_STUDIO: (
            "lm_studio_api_base",
            "lm_studio_api_key",
            "lm_studio_model",
        ),
        LLMServiceEnum.GEMINI: ("gemini_api_base", "gemini_api_key", "gemini_model"),
        LLMServiceEnum.CHATGLM: (
            "chatglm_api_base",
            "chatglm_api_key",
            "chatglm_model",
        ),
        LLMServiceEnum.PUBLIC: ("public_api_base", "public_api_key", "public_model"),
    }
    fields = mapping.get(service)
    if not fields:
        return "", "", ""
    return tuple(str(_value(cfg, field, "") or "").strip() for field in fields)


def parse_speaker_profiles(
    raw: Any, provider: Optional[str] = None
) -> dict[str, SpeakerProfile]:
    """解析持久化/传入的说话人配置。

    支持两种结构：
    - ``{"Alice": {"voice": "...", ...}}``
    - 按提供商分组：``{"edge": {"Alice": {...}}, "index_tts": {...}}``
      此时传 provider 取对应分组。
    """
    data = raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            data = {}
        else:
            try:
                data = json.loads(text)
            except Exception:
                data = {}
    if not isinstance(data, dict):
        return {}
    if provider:
        nested = data.get(provider)
        if isinstance(nested, dict) and (
            not nested or any(isinstance(v, dict) for v in nested.values())
        ):
            data = nested
        elif any(key in _PROVIDERS for key in data.keys()):
            # 已经是按提供商分组的结构，但当前提供商没有配置
            data = {}
    profiles: dict[str, SpeakerProfile] = {}
    for name, values in data.items():
        if not isinstance(values, dict):
            continue
        clean_name = str(name).strip() or "default"
        profiles[clean_name] = SpeakerProfile(
            name=clean_name,
            voice=_optional_str(values.get("voice")),
            clone_audio_path=_optional_str(
                values.get("clone_audio_path") or values.get("clone_audio")
            ),
            clone_audio_text=_optional_str(
                values.get("clone_audio_text") or values.get("clone_text")
            ),
            style_prompt=_optional_str(
                values.get("style_prompt") or values.get("style")
            ),
        )
    return profiles


def _optional_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _merge_profiles(
    base: dict[str, SpeakerProfile], overrides: dict[str, SpeakerProfile]
) -> dict[str, SpeakerProfile]:
    for name, override in overrides.items():
        target = base.get(name) or SpeakerProfile(name=name)
        if override.voice:
            target.voice = override.voice
        if override.clone_audio_path:
            target.clone_audio_path = override.clone_audio_path
            # 显式换了参考音频时，若本次也给了文本就一起更新；否则清空旧文本避免错配
            target.clone_audio_text = override.clone_audio_text
        elif override.clone_audio_text:
            target.clone_audio_text = override.clone_audio_text
        if override.style_prompt:
            target.style_prompt = override.style_prompt
        base[name] = target
    return base


def build_dubbing_config(
    cfg,
    *,
    provider: Optional[str] = None,
    voice: Optional[str] = None,
    ref_audio: Optional[str] = None,
    clone_text: Optional[str] = None,
    api_key: Optional[str] = None,
    api_base: Optional[str] = None,
    model: Optional[str] = None,
    index_tts_dir: Optional[str] = None,
    index_tts_version: Optional[str] = None,
    language: Optional[str] = None,
    speed: Optional[float] = None,
    gain: Optional[float] = None,
    style_prompt: Optional[str] = None,
    fit_timing: Optional[bool] = None,
    mix_original: Optional[bool] = None,
    duck_original: Optional[bool] = None,
    audio_mode: Optional[str] = None,
    original_volume: Optional[float] = None,
    rewrite_too_long: Optional[bool] = None,
    speaker_profiles: Optional[dict[str, SpeakerProfile]] = None,
) -> DubbingConfig:
    """合并命令行/界面显式参数与持久化设置。"""
    provider_name = normalize_dubbing_provider(
        provider if provider is not None else _value(cfg, "dubbing_provider", "edge")
    )

    profiles = parse_speaker_profiles(
        _value(cfg, "dubbing_speaker_profiles", "{}"), provider_name
    )
    if speaker_profiles:
        _merge_profiles(profiles, speaker_profiles)

    chosen_api_key = ""
    chosen_api_base = ""
    chosen_model = ""

    if provider_name == "edge":
        chosen_voice = (
            voice
            if voice is not None
            else str(_value(cfg, "dubbing_edge_voice", "zh-CN-XiaoxiaoNeural") or "")
        )
        chosen_ref = ""
    elif provider_name == "index_tts":
        chosen_ref = str(
            (
                ref_audio
                if ref_audio is not None
                else _value(cfg, "dubbing_index_tts_ref_audio", "")
            )
            or ""
        ).strip()
        # 命令行 --voice 对本地克隆也接受参考音频路径
        if not chosen_ref and voice:
            chosen_ref = str(voice).strip()
        chosen_voice = chosen_ref
    elif provider_name == "siliconflow":
        chosen_model = str(
            model
            if model is not None
            else _value(cfg, "dubbing_siliconflow_model", SILICONFLOW_MODEL)
            or SILICONFLOW_MODEL
        ).strip()
        raw_voice = (
            voice
            if voice is not None
            else _value(
                cfg, "dubbing_siliconflow_voice", SILICONFLOW_DEFAULT_VOICE
            )
            or SILICONFLOW_DEFAULT_VOICE
        )
        chosen_voice = normalize_siliconflow_voice(str(raw_voice), chosen_model)
        ref_explicit = ref_audio is not None
        ref_value = str(
            (
                ref_audio
                if ref_explicit
                else _value(cfg, "dubbing_siliconflow_ref_audio", "")
            )
            or ""
        ).strip()
        if ref_explicit and clone_text is None:
            clone_text_value = ""
        else:
            clone_text_value = str(
                (
                    clone_text
                    if clone_text is not None
                    else _value(cfg, "dubbing_siliconflow_clone_text", "")
                )
                or ""
            ).strip()
        chosen_api_key = str(
            (
                api_key
                if api_key is not None
                else _value(cfg, "dubbing_siliconflow_api_key", "")
            )
            or os.environ.get("SILICONFLOW_API_KEY")
            or ""
        ).strip()
        chosen_api_base = str(
            (
                api_base
                if api_base is not None
                else _value(cfg, "dubbing_siliconflow_api_base", "")
            )
            or SILICONFLOW_DEFAULT_BASE
        ).strip()
        if ref_explicit and not ref_value:
            if clone_text_value:
                raise ValueError("填写了参考原文，但还没有选择参考音频")
            # 界面默认不带参考音频；清掉旧配置里遗留的默认克隆音频，避免被隐藏复用
            stale_default = profiles.get("default")
            if stale_default is not None:
                stale_default.clone_audio_path = None
                stale_default.clone_audio_text = None
        if ref_value:
            default_profile = profiles.setdefault(
                "default", SpeakerProfile(name="default")
            )
            if ref_explicit or not default_profile.clone_audio_path:
                default_profile.clone_audio_path = ref_value
                default_profile.clone_audio_text = clone_text_value or None
    elif provider_name == "gemini":
        chosen_model = str(
            model
            if model is not None
            else _value(cfg, "dubbing_gemini_model", GEMINI_MODEL) or GEMINI_MODEL
        ).strip()
        raw_voice = (
            voice
            if voice is not None
            else _value(cfg, "dubbing_gemini_voice", GEMINI_DEFAULT_VOICE)
            or GEMINI_DEFAULT_VOICE
        )
        chosen_voice = normalize_gemini_voice(str(raw_voice))
        if chosen_voice and chosen_voice not in GEMINI_VOICE_NAMES:
            raise ValueError(f"未知的 Gemini 音色：{chosen_voice}")
        chosen_api_key = str(
            (
                api_key
                if api_key is not None
                else _value(cfg, "dubbing_gemini_api_key", "")
            )
            or os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY")
            or ""
        ).strip()
        chosen_api_base = str(
            (
                api_base
                if api_base is not None
                else _value(cfg, "dubbing_gemini_api_base", "")
            )
            or GEMINI_DEFAULT_BASE
        ).strip()
    else:  # openai compatible
        chosen_model = str(
            model
            if model is not None
            else _value(cfg, "dubbing_openai_model", OPENAI_TTS_DEFAULT_MODEL)
            or OPENAI_TTS_DEFAULT_MODEL
        ).strip() or OPENAI_TTS_DEFAULT_MODEL
        raw_voice = (
            voice
            if voice is not None
            else _value(cfg, "dubbing_openai_voice", OPENAI_TTS_DEFAULT_VOICE)
            or OPENAI_TTS_DEFAULT_VOICE
        )
        chosen_voice = str(raw_voice or OPENAI_TTS_DEFAULT_VOICE).strip()
        chosen_api_key = str(
            (
                api_key
                if api_key is not None
                else _value(cfg, "dubbing_openai_api_key", "")
            )
            or os.environ.get("OPENAI_API_KEY")
            or os.environ.get("OPENAI_TTS_API_KEY")
            or ""
        ).strip()
        chosen_api_base = str(
            (
                api_base
                if api_base is not None
                else _value(cfg, "dubbing_openai_api_base", "")
            )
            or OPENAI_TTS_DEFAULT_BASE
        ).strip()

    if provider_name == "siliconflow":
        for profile in profiles.values():
            if profile.voice:
                profile.voice = normalize_siliconflow_voice(
                    profile.voice, chosen_model
                )
    elif provider_name == "gemini":
        for name, profile in profiles.items():
            if profile.voice:
                profile.voice = normalize_gemini_voice(profile.voice)
                if profile.voice not in GEMINI_VOICE_NAMES:
                    raise ValueError(
                        f"说话人 {name} 使用了未知的 Gemini 音色：{profile.voice}"
                    )

    _validate_provider_profiles(provider_name, profiles)

    llm_base, llm_key, llm_model = active_llm_settings(cfg)
    if fit_timing is None:
        fit_timing = bool(_value(cfg, "dubbing_fit_timing", True))
    if speed is None:
        speed = float(_value(cfg, "dubbing_speed", 1.0) or 1.0)
    if gain is None:
        gain = float(_value(cfg, "dubbing_gain", 0.0) or 0.0)
    if style_prompt is None:
        style_prompt = str(_value(cfg, "dubbing_style_prompt", "") or "")
    if mix_original is None:
        mix_original = bool(_value(cfg, "dubbing_mix_original", False))
    if duck_original is None:
        duck_original = bool(_value(cfg, "dubbing_duck_original", False))

    if audio_mode is not None:
        mode = str(audio_mode).strip().lower()
        if mode == "replace":
            mix_original, duck_original = False, False
        elif mode == "mix":
            mix_original, duck_original = True, False
        elif mode == "duck":
            mix_original, duck_original = True, True
        else:
            raise ValueError(f"不支持的原声处理模式：{audio_mode}")
    if not mix_original:
        duck_original = False

    if original_volume is None:
        original_volume = float(_value(cfg, "dubbing_original_volume", 25) or 0) / 100.0
    if rewrite_too_long is None:
        rewrite_too_long = bool(_value(cfg, "dubbing_rewrite_too_long", False))

    version = str(
        index_tts_version
        if index_tts_version is not None
        else _value(cfg, "dubbing_index_tts_model", "2.5")
    )
    lang = str(
        language
        if language is not None
        else _value(cfg, "dubbing_index_tts_lang", "auto")
    )

    return DubbingConfig(
        provider=provider_name,
        voice=chosen_voice,
        api_key=chosen_api_key,
        base_url=chosen_api_base,
        model=chosen_model,
        style_prompt=str(style_prompt or "").strip(),
        speed=max(0.5, min(2.0, float(speed))),
        gain=max(-10.0, min(10.0, float(gain))),
        use_cache=True,
        speaker_profiles=profiles,
        fit_mode="tempo" if fit_timing else "none",
        max_speed=1.4,
        stretch_to_fit=False,
        min_speed=1.0,
        rewrite_too_long=rewrite_too_long,
        llm_api_key=llm_key,
        llm_api_base=llm_base,
        llm_model=llm_model,
        mix_original_audio=bool(mix_original),
        duck_original_audio=bool(duck_original),
        original_audio_volume=max(0.0, min(1.0, float(original_volume))),
        index_tts_home=str(
            index_tts_dir
            if index_tts_dir is not None
            else _value(cfg, "dubbing_index_tts_dir", "")
            or ""
        ).strip(),
        index_tts_model_version="2" if version == "2" else "2.5",
        index_tts_language=lang or "auto",
        index_tts_device="auto",
    )


def _validate_provider_profiles(
    provider: str, profiles: dict[str, SpeakerProfile]
) -> None:
    for name, profile in profiles.items():
        label = "默认说话人" if name == "default" else f"说话人 {name}"
        if provider in ("edge", "gemini", "openai") and profile.clone_audio_path:
            engine = {
                "edge": "Edge TTS",
                "gemini": "Gemini TTS",
                "openai": "OpenAI 兼容 TTS",
            }[provider]
            raise ValueError(f"{engine} 不支持声音克隆（{label}）")
        if provider == "siliconflow" and profile.clone_audio_path:
            if not profile.clone_audio_text:
                raise ValueError(
                    f"SiliconFlow 声音克隆需要参考音频文本（{label}）"
                )
        if provider == "siliconflow" and profile.clone_audio_text and not profile.clone_audio_path:
            raise ValueError(
                f"填写了参考音频文本但没有参考音频（{label}）"
            )


__all__ = [
    "active_llm_settings",
    "build_dubbing_config",
    "normalize_dubbing_provider",
    "parse_speaker_profiles",
]
