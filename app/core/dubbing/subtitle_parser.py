"""把字幕文件解析成配音片段。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.core.bk_asr.asr_data import ASRData

from .models import DubbingSegment

_BRACKET_SPEAKER_RE = re.compile(
    r"^\s*[\[\(【](?P<speaker>[^\]\)】]{1,40})[\]\)】]\s*(?P<text>.+)$", re.S
)
_COLON_SPEAKER_RE = re.compile(
    r"^\s*(?P<speaker>[\w\u4e00-\u9fff ._-]{1,40})\s*[:：]\s*(?P<text>.+)$", re.S
)


def load_dubbing_segments(path: str, *, text_track: str = "auto") -> list[DubbingSegment]:
    """加载 SRT/ASS/VTT/JSON 字幕，并识别可选的说话人标签。

    支持的说话人写法：``[Alice] Hello``、``Alice: Hello``、``【小明】你好``。
    JSON 可以是数组或以字幕序号为键的对象，字段包含 ``start_time``/``end_time``
    （毫秒）、``text`` 或 ``original_subtitle``，以及可选的 ``speaker``。
    """
    subtitle_path = Path(path)
    if subtitle_path.suffix.lower() == ".json":
        data = json.loads(subtitle_path.read_text(encoding="utf-8"))
        return _from_json(data, text_track)

    asr_data = ASRData.from_subtitle_file(path)
    segments: list[DubbingSegment] = []
    for index, seg in enumerate(asr_data.segments, 1):
        raw_text = _select_text(seg.text, seg.translated_text, text_track)
        speaker, text = split_speaker(raw_text)
        if text.strip():
            segments.append(
                DubbingSegment(
                    index=index,
                    start_ms=max(0, int(seg.start_time)),
                    end_ms=max(0, int(seg.end_time)),
                    speaker=speaker,
                    text=text.strip(),
                )
            )
    return segments


def split_speaker(text: str) -> tuple[str, str]:
    """从台词中拆出可选的说话人名；没有标签时返回 default。"""
    cleaned = (text or "").strip()
    for pattern in (_BRACKET_SPEAKER_RE, _COLON_SPEAKER_RE):
        match = pattern.match(cleaned)
        if match:
            speaker = match.group("speaker").strip()
            content = match.group("text").strip()
            if (
                pattern is _COLON_SPEAKER_RE
                and re.fullmatch(r"\d+(?:\.\d+)?", speaker)
            ):
                # “12:30 出发”之类的时间/数字不应误判为说话人
                continue
            if speaker and content:
                return speaker, content
    return "default", cleaned


def _select_text(original: str, translated: str, text_track: str) -> str:
    if text_track in {"source", "original", "first"}:
        return original
    if text_track in {"target", "translated", "second"}:
        return translated or original
    return translated or original


def _from_json(data: Any, text_track: str) -> list[DubbingSegment]:
    if isinstance(data, dict):
        items = [
            data[k]
            for k in sorted(data.keys(), key=lambda x: int(x) if str(x).isdigit() else str(x))
        ]
    elif isinstance(data, list):
        items = data
    else:
        raise ValueError("配音 JSON 字幕必须是对象或数组")

    segments: list[DubbingSegment] = []
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict):
            continue
        original = str(item.get("text") or item.get("original_subtitle") or "")
        translated = str(item.get("translated_text") or item.get("translated_subtitle") or "")
        raw_text = _select_text(original, translated, text_track)
        speaker = str(item.get("speaker") or "").strip()
        if speaker:
            text = raw_text.strip()
        else:
            speaker, text = split_speaker(raw_text)
        if not text:
            continue
        segments.append(
            DubbingSegment(
                index=int(item.get("index") or index),
                start_ms=max(0, int(item["start_time"])),
                end_ms=max(0, int(item["end_time"])),
                speaker=speaker or "default",
                text=text,
            )
        )
    return segments
