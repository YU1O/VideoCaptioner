# coding=utf-8
"""通用音色设计引擎注册表。

界面只依赖 ``list_voice_design_engines`` / ``get_voice_design_engine``，
以后接入其他音色设计模型时在这个文件注册即可。
"""

from __future__ import annotations

from typing import Callable

from .base import (
    ProgressCallback,
    VoiceDesignEngine,
    VoiceDesignEngineInfo,
    VoiceDesignRequest,
    VoiceDesignResult,
)
from .qwen3_tts import Qwen3TTSVoiceDesignEngine

_ENGINE_FACTORIES: dict[str, Callable[[], VoiceDesignEngine]] = {
    Qwen3TTSVoiceDesignEngine.info.id: Qwen3TTSVoiceDesignEngine,
}
_ENGINES: dict[str, VoiceDesignEngine] = {}
_ORDER = [Qwen3TTSVoiceDesignEngine.info.id]


def register_voice_design_engine(
    engine_id: str, factory: Callable[[], VoiceDesignEngine]
) -> None:
    """注册新的音色设计引擎（供后续扩展使用）。"""
    _ENGINE_FACTORIES[engine_id] = factory
    if engine_id not in _ORDER:
        _ORDER.append(engine_id)


def list_voice_design_engines() -> list[VoiceDesignEngineInfo]:
    infos: list[VoiceDesignEngineInfo] = []
    for engine_id in _ORDER:
        factory = _ENGINE_FACTORIES.get(engine_id)
        if factory is None:
            continue
        infos.append(factory().info)
    return infos


def get_voice_design_engine(engine_id: str) -> VoiceDesignEngine:
    engine_id = (engine_id or "").strip() or _ORDER[0]
    factory = _ENGINE_FACTORIES.get(engine_id)
    if factory is None:
        raise ValueError(f"未知的音色设计引擎：{engine_id}")
    engine = _ENGINES.get(engine_id)
    if engine is None:
        engine = factory()
        _ENGINES[engine_id] = engine
    return engine


def release_voice_design_engines() -> None:
    """关闭所有已加载的引擎，释放 GPU 显存 / 子进程。"""
    engines = list(_ENGINES.values())
    for engine in engines:
        try:
            engine.close()
        except Exception:
            pass


__all__ = [
    "ProgressCallback",
    "VoiceDesignEngine",
    "VoiceDesignEngineInfo",
    "VoiceDesignRequest",
    "VoiceDesignResult",
    "get_voice_design_engine",
    "list_voice_design_engines",
    "register_voice_design_engine",
    "release_voice_design_engines",
]
