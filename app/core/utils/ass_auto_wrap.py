"""旧版 ASS 换行入口的兼容封装。

默认硬字幕流程和旧预览仍从这里导入；实际实现统一使用
`app.core.subtitle.ass_utils` 的像素宽度断行，避免两套换行逻辑产生差异。
"""

from app.core.subtitle.ass_utils import auto_wrap_ass_file

__all__ = ["auto_wrap_ass_file"]
