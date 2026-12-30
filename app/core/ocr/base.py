"""OCR 引擎协议。

硬字幕提取只需要很小的识别接口：输入一帧 RGB 图像，返回文本、置信度与四点框。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import numpy as np

Polygon = tuple[tuple[float, float], ...]
BBox = tuple[float, float, float, float]


class OcrError(Exception):
    """OCR 引擎不可用或识别失败。"""


@dataclass(frozen=True)
class OcrLine:
    """一行 OCR 结果；box 为图像像素坐标的四点框（左上→右上→右下→左下）。"""

    text: str
    score: float
    box: Polygon

    @property
    def bbox(self) -> BBox:
        xs = [p[0] for p in self.box]
        ys = [p[1] for p in self.box]
        return (min(xs), min(ys), max(xs), max(ys))

    @property
    def cy(self) -> float:
        ys = [p[1] for p in self.box]
        return (min(ys) + max(ys)) / 2.0

    @property
    def height(self) -> float:
        ys = [p[1] for p in self.box]
        return max(ys) - min(ys)


def bbox_of(box: Polygon) -> BBox:
    xs = [p[0] for p in box]
    ys = [p[1] for p in box]
    return (min(xs), min(ys), max(xs), max(ys))


class OcrEngine(ABC):
    """图像 OCR 引擎；同一工作线程内串行复用即可。"""

    @property
    @abstractmethod
    def name(self) -> str:
        """引擎短名（用于日志/诊断）。"""

    @abstractmethod
    def recognize(self, image: np.ndarray) -> list[OcrLine]:
        """检测并识别整张图（HxWx3 RGB），无文本返回空列表。"""

    @abstractmethod
    def detect(self, image: np.ndarray) -> list[BBox]:
        """只做文本检测，返回轴对齐包围盒列表。"""

    def warmup(self) -> None:
        """可选：提前启动/检查引擎。"""
