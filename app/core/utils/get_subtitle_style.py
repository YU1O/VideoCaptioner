from app.config import SUBTITLE_STYLE_PATH
from app.core.subtitle.style_manager import load_style


def get_subtitle_style(style_name: str) -> str:
    """获取字幕样式内容

    Args:
        style_name: 样式名称

    Returns:
        str: ASS 样式字符串，如果样式文件不存在则返回 None
    """
    style = load_style(style_name, mode="ass") or load_style(
        "default", mode="ass"
    )
    if style is not None:
        return style.to_ass_string()

    style_path = SUBTITLE_STYLE_PATH / f"{style_name}.txt"
    if style_path.exists():
        return style_path.read_text(encoding="utf-8")
    return None