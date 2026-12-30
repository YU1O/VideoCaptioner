"""OCR 引擎实现与工厂。"""

from .base import BBox, OcrEngine, OcrError, OcrLine, Polygon, bbox_of
from .paddle_bridge import (
    DEFAULT_DEVICE,
    PaddleOcrBridgeEngine,
    create_paddle_ocr_engine,
    paddle_ocr_ready,
)

__all__ = [
    "BBox",
    "DEFAULT_DEVICE",
    "OcrEngine",
    "OcrError",
    "OcrLine",
    "PaddleOcrBridgeEngine",
    "Polygon",
    "bbox_of",
    "create_paddle_ocr_engine",
    "paddle_ocr_ready",
]
