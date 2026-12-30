"""参考音频预设目录管理。

预设文件保存在程序目录下的 ``voice_presets`` 文件夹（可用环境变量覆盖），
界面里的参考音频下拉直接读取这个目录。
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Optional

from app.common.local_paths import get_voice_presets_dir

PRESET_AUDIO_EXTENSIONS = (".wav", ".mp3", ".flac", ".m4a", ".ogg", ".opus")
_INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_MAX_PRESET_STEM_LENGTH = 80
_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def list_voice_presets(directory: Optional[str | Path] = None) -> list[Path]:
    """列出预设目录中的音频文件，按文件名排序。"""
    root = Path(directory) if directory else get_voice_presets_dir(ensure=True)
    if not root.is_dir():
        return []
    files = [
        path
        for path in root.iterdir()
        if path.is_file()
        and not path.name.startswith(".")
        and path.suffix.lower() in PRESET_AUDIO_EXTENSIONS
    ]
    return sorted(files, key=lambda p: p.name.casefold())


def is_voice_preset_path(path: str | Path, directory: Optional[str | Path] = None) -> bool:
    """判断路径是否位于预设目录内。"""
    root = Path(directory) if directory else get_voice_presets_dir(ensure=True)
    try:
        candidate = Path(path).expanduser().resolve()
        root = root.expanduser().resolve()
        return candidate.parent == root and candidate.suffix.lower() in PRESET_AUDIO_EXTENSIONS
    except Exception:
        return False


def normalize_preset_name(name: str, source_suffix: str = ".wav") -> str:
    """清理用户输入的预设名称，并补上音频扩展名。"""
    text = (name or "").strip()
    suffix = (source_suffix or ".wav").lower()
    if suffix not in PRESET_AUDIO_EXTENSIONS:
        suffix = ".wav"
    if text.lower().endswith(suffix):
        stem = text[: -len(suffix)].strip()
    elif Path(text).suffix.lower() in PRESET_AUDIO_EXTENSIONS:
        # 不论用户写什么扩展名，都以源文件实际格式为准，避免内容与扩展名不一致
        stem = Path(text).stem.strip()
    else:
        stem = text
    stem = _INVALID_NAME_CHARS.sub("_", stem).strip(" .")
    if not stem:
        raise ValueError("预设名称不能为空")
    stem = re.sub(r"\s+", " ", stem)
    if len(stem) > _MAX_PRESET_STEM_LENGTH:
        stem = stem[:_MAX_PRESET_STEM_LENGTH].rstrip(" .")
    if not stem:
        raise ValueError("预设名称不能为空")
    if stem.upper() in _RESERVED_NAMES:
        stem += "_voice"
    return f"{stem}{suffix}"


def save_voice_preset(
    source_path: str | Path,
    name: str,
    directory: Optional[str | Path] = None,
    overwrite: bool = False,
) -> Path:
    """把参考音频复制到预设目录。

    同名文件存在且 ``overwrite=False`` 时抛出 ``FileExistsError``。
    """
    source = Path(source_path).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"参考音频不存在：{source}")
    if source.suffix.lower() not in PRESET_AUDIO_EXTENSIONS:
        raise ValueError(f"不支持的音频格式：{source.suffix or '未知'}")
    root = Path(directory) if directory else get_voice_presets_dir(ensure=True)
    root.mkdir(parents=True, exist_ok=True)
    filename = normalize_preset_name(name, source.suffix)
    target = root / filename
    try:
        same_file = source.resolve() == target.resolve()
    except Exception:
        same_file = False
    if same_file:
        return target
    if target.exists() and not overwrite:
        raise FileExistsError(str(target))
    temp_path = target.with_name(f".{target.name}.tmp{target.suffix}")
    try:
        shutil.copy2(source, temp_path)
        os.replace(temp_path, target)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except Exception:
            pass
    return target
