"""
跨平台工具函数
"""

import logging
import os
import platform
import subprocess

logger = logging.getLogger(__name__)


def open_folder(path):
    """
    跨平台打开文件夹

    Args:
        path: 要打开的文件夹路径
    """
    system = platform.system()

    if system == "Windows":
        if hasattr(os, "startfile"):
            getattr(os, "startfile")(path)
        else:
            subprocess.Popen(["explorer", path])
    elif system == "Darwin":  # macOS
        subprocess.Popen(["open", path])
    elif system == "Linux":
        subprocess.Popen(["xdg-open", path])
    else:
        # 其他系统，尝试使用默认方式
        try:
            subprocess.Popen(["xdg-open", path])
        except (OSError, subprocess.SubprocessError):
            logger.warning(f"无法在当前系统打开文件夹: {path}")


def reveal_in_explorer(file_path):
    """跨平台在文件管理器中显示并选中文件"""
    system = platform.system()
    try:
        if system == "Windows":
            if hasattr(os, "startfile"):
                subprocess.Popen(
                    ["explorer", "/select,", os.path.normpath(str(file_path))]
                )
            else:
                open_folder(os.path.dirname(str(file_path)))
        elif system == "Darwin":
            subprocess.Popen(["open", "-R", str(file_path)])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(str(file_path))])
    except (OSError, subprocess.SubprocessError):
        logger.warning(f"无法在文件管理器中显示文件: {file_path}")


def open_file(path):
    """跨平台使用默认程序打开文件"""
    system = platform.system()
    try:
        if system == "Windows":
            if hasattr(os, "startfile"):
                getattr(os, "startfile")(str(path))
            else:
                subprocess.Popen([str(path)], shell=True)
        elif system == "Darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except (OSError, subprocess.SubprocessError):
        logger.warning(f"无法在当前系统打开文件: {path}")


def get_subprocess_kwargs() -> dict:
    """获取跨平台的 subprocess 参数"""
    kwargs = {}
    if platform.system() == "Windows":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if creationflags:
            kwargs["creationflags"] = creationflags
    return kwargs


def is_macos() -> bool:
    """检测是否为 macOS 系统"""
    return platform.system() == "Darwin"


def is_windows() -> bool:
    """检测是否为 Windows 系统"""
    return platform.system() == "Windows"


def is_linux() -> bool:
    """检测是否为 Linux 系统"""
    return platform.system() == "Linux"


def get_available_transcribe_models():
    """获取当前平台可用的转录模型列表

    macOS 上不支持 FasterWhisper，因为它依赖 CUDA/CuDNN
    """
    from app.core.entities import TranscribeModelEnum

    all_models = list(TranscribeModelEnum)
    if is_macos():
        return [
            model for model in all_models if model != TranscribeModelEnum.FASTER_WHISPER
        ]
    return all_models


def is_model_available(model) -> bool:
    """检查指定模型是否在当前平台可用"""
    from app.core.entities import TranscribeModelEnum

    if is_macos() and model == TranscribeModelEnum.FASTER_WHISPER:
        return False
    return True