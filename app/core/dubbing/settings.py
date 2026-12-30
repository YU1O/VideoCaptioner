"""把应用设置转换成配音管线配置。"""

from __future__ import annotations

from typing import Optional

from app.core.entities import LLMServiceEnum

from .models import DubbingConfig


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


def build_dubbing_config(
    cfg,
    *,
    provider: Optional[str] = None,
    voice: Optional[str] = None,
    ref_audio: Optional[str] = None,
    index_tts_dir: Optional[str] = None,
    index_tts_version: Optional[str] = None,
    language: Optional[str] = None,
    fit_timing: Optional[bool] = None,
    mix_original: Optional[bool] = None,
    original_volume: Optional[float] = None,
    rewrite_too_long: Optional[bool] = None,
) -> DubbingConfig:
    """合并命令行/界面显式参数与持久化设置。"""
    provider_name = normalize_dubbing_provider(
        provider if provider is not None else _value(cfg, "dubbing_provider", "edge")
    )

    if provider_name == "edge":
        chosen_voice = (
            voice
            if voice is not None
            else str(_value(cfg, "dubbing_edge_voice", "zh-CN-XiaoxiaoNeural") or "")
        )
        chosen_ref = ""
    else:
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

    llm_base, llm_key, llm_model = active_llm_settings(cfg)
    if fit_timing is None:
        fit_timing = bool(_value(cfg, "dubbing_fit_timing", True))
    if mix_original is None:
        mix_original = bool(_value(cfg, "dubbing_mix_original", False))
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
        use_cache=True,
        fit_mode="tempo" if fit_timing else "none",
        max_speed=1.35,
        stretch_to_fit=False,
        min_speed=1.0,
        rewrite_too_long=rewrite_too_long,
        llm_api_key=llm_key,
        llm_api_base=llm_base,
        llm_model=llm_model,
        mix_original_audio=bool(mix_original),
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
