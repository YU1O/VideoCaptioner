# coding=utf-8
"""本地 ASR 引擎和音频预处理的路径解析。

默认路径集中在本模块，可通过下列环境变量覆盖：
- VIDEO_CAPTIONER_LOCAL_AI_ROOT: 本地 AI 项目根目录，默认 ``C:\\AI``
- QWEN3_ASR_HOME: Qwen3-Audio/ASR 项目目录
- MOSS_ASR_HOME: MOSS-Transcribe-Diarize 项目目录
- PADDLE_OCR_HOME: Paddle-OCR 项目目录
- INDEX_TTS_HOME: Index-TTS 项目目录
- VIDEO_CAPTIONER_PREP_HOME: 音频预处理目录，默认 ``<安装目录>/prep``

未显式设置环境变量时，会优先根据模型目录向上查找桥接脚本所在的项目目录；
找不到时再回退到默认根目录。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional, Union

from app.config import ROOT_PATH

ENV_LOCAL_AI_ROOT = "VIDEO_CAPTIONER_LOCAL_AI_ROOT"
ENV_QWEN3_ASR_HOME = "QWEN3_ASR_HOME"
ENV_MOSS_ASR_HOME = "MOSS_ASR_HOME"
ENV_PADDLE_OCR_HOME = "PADDLE_OCR_HOME"
ENV_INDEX_TTS_HOME = "INDEX_TTS_HOME"
ENV_QWEN3_TTS_HOME = "QWEN3_TTS_HOME"
ENV_PREP_HOME = "VIDEO_CAPTIONER_PREP_HOME"
ENV_VOICE_PRESETS_DIR = "VIDEO_CAPTIONER_VOICE_PRESETS_DIR"

DEFAULT_LOCAL_AI_ROOT = r"C:\AI"

PathLike = Union[str, Path]


def _env_path(name: str) -> Optional[Path]:
    value = os.environ.get(name, "").strip()
    if not value:
        return None
    return Path(value).expanduser()


def get_install_root() -> Path:
    """返回 VideoCaptioner 安装目录（app 的上一级）。"""
    return ROOT_PATH.resolve().parent


def get_prep_home() -> Path:
    """返回音频预处理目录；默认使用安装目录下的 prep。"""
    explicit = _env_path(ENV_PREP_HOME)
    if explicit is not None:
        return explicit
    return get_install_root() / "prep"


def _find_home_from_path(
    model_dir: Optional[PathLike], markers: tuple[str, ...]
) -> Optional[Path]:
    if not model_dir:
        return None
    try:
        path = Path(str(model_dir)).expanduser()
    except Exception:
        return None
    candidates = [path, *list(path.parents)[:6]]
    for candidate in candidates:
        for marker in markers:
            try:
                if (candidate / marker).exists():
                    return candidate
            except OSError:
                continue
    return None


def resolve_qwen3_asr_home(model_dir: Optional[PathLike] = None) -> Path:
    """返回 Qwen3-ASR 项目目录（含 .venv 与桥接脚本）。"""
    explicit = _env_path(ENV_QWEN3_ASR_HOME)
    if explicit is not None:
        return explicit
    detected = _find_home_from_path(
        model_dir,
        ("video_captioner_bridge.py", "video_captioner_aligner_bridge.py"),
    )
    if detected is not None:
        return detected
    root = _env_path(ENV_LOCAL_AI_ROOT) or Path(DEFAULT_LOCAL_AI_ROOT)
    return root / "Qwen3-Audio" / "ASR"


def resolve_moss_asr_home(model_dir: Optional[PathLike] = None) -> Path:
    """返回 MOSS-Transcribe-Diarize 项目目录（含 .venv 与桥接脚本）。"""
    explicit = _env_path(ENV_MOSS_ASR_HOME)
    if explicit is not None:
        return explicit
    detected = _find_home_from_path(model_dir, ("video_captioner_bridge.py",))
    if detected is not None:
        return detected
    root = _env_path(ENV_LOCAL_AI_ROOT) or Path(DEFAULT_LOCAL_AI_ROOT)
    return root / "MOSS-Transcribe-Diarize"


def resolve_paddle_ocr_home(explicit_dir: Optional[PathLike] = None) -> Path:
    """返回 Paddle-OCR 项目目录（含 bridge.py、.venv 和 models）。

    优先级：显式参数 > PADDLE_OCR_HOME 环境变量 > 本地 AI 根目录下的 Paddle-OCR。
    """
    if explicit_dir:
        return Path(str(explicit_dir)).expanduser()
    explicit = _env_path(ENV_PADDLE_OCR_HOME)
    if explicit is not None:
        return explicit
    root = _env_path(ENV_LOCAL_AI_ROOT) or Path(DEFAULT_LOCAL_AI_ROOT)
    return root / "Paddle-OCR"


def resolve_index_tts_home(explicit_dir: Optional[PathLike] = None) -> Path:
    """返回 Index-TTS 项目目录（含 indextts/、checkpoints/ 与独立 .venv）。

    优先级：显式参数 > INDEX_TTS_HOME 环境变量 > 本地 AI 根目录下的 Index-TTS。
    """
    if explicit_dir:
        return Path(str(explicit_dir)).expanduser()
    explicit = _env_path(ENV_INDEX_TTS_HOME)
    if explicit is not None:
        return explicit
    root = _env_path(ENV_LOCAL_AI_ROOT) or Path(DEFAULT_LOCAL_AI_ROOT)
    return root / "Index-TTS"


def resolve_qwen3_tts_home(explicit_dir: Optional[PathLike] = None) -> Path:
    """返回 Qwen3-TTS 项目目录（含 qwen_tts/ 与 models/）。

    优先级：显式参数 > QWEN3_TTS_HOME 环境变量 > 本地 AI 根目录下的 Qwen3-Audio/TTS。
    """
    if explicit_dir:
        return Path(str(explicit_dir)).expanduser()
    explicit = _env_path(ENV_QWEN3_TTS_HOME)
    if explicit is not None:
        return explicit
    root = _env_path(ENV_LOCAL_AI_ROOT) or Path(DEFAULT_LOCAL_AI_ROOT)
    return root / "Qwen3-Audio" / "TTS"


def get_voice_presets_dir(ensure: bool = True) -> Path:
    """返回参考音频预设目录；默认位于程序目录下的 voice_presets。"""
    explicit = _env_path(ENV_VOICE_PRESETS_DIR)
    path = explicit if explicit is not None else get_install_root() / "voice_presets"
    if ensure:
        path.mkdir(parents=True, exist_ok=True)
    return path