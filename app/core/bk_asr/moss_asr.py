# coding=utf-8
"""VideoCaptioner 的本地 MOSS-Transcribe-Diarize 后端。

通过子进程调用独立 MOSS 项目环境（可通过 MOSS_ASR_HOME 指定）中的模型；
默认只取句子正文和句子级时间戳，说话人编号保留在桥接 JSON 里但不写入字幕正文。
开启单字时间戳时，再用独立 Qwen3 环境（QWEN3_ASR_HOME）中的 Qwen3-ForcedAligner 做二次对齐。
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from ...common.local_paths import resolve_moss_asr_home, resolve_qwen3_asr_home
from ..utils.logger import setup_logger
from .asr_data import ASRDataSeg
from .base import BaseASR
from .local_bridge import (
    remap_bridge_segments,
    run_audio_preprocess,
    run_engine_bridge,
    segments_from_bridge,
)

logger = setup_logger("moss_asr")


def _prefix_speakers_on_aligned_segments(
    aligned_segments: List[Dict[str, Any]],
    original_segments: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """给单字时间戳结果按原句归属补上说话人，只在每句第一个字前加一次前缀。"""
    original: List[tuple[float, float, str]] = []
    for item in original_segments or []:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item.get("start", 0.0))
            end_raw = item.get("end", start)
            end = float(end_raw) if end_raw is not None else start
        except (TypeError, ValueError):
            continue
        original.append((start, max(start, end), str(item.get("speaker") or "").strip()))
    if not original or not any(speaker for _, _, speaker in original):
        return aligned_segments

    prefixed: set[int] = set()
    result: List[Dict[str, Any]] = []
    for item in aligned_segments or []:
        if not isinstance(item, dict):
            continue
        seg = dict(item)
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        try:
            start = float(seg.get("start", 0.0))
            end_raw = seg.get("end", start)
            end = float(end_raw) if end_raw is not None else start
        except (TypeError, ValueError):
            start = end = 0.0
        if end < start:
            end = start
        mid = (start + end) / 2.0
        best_index: int | None = None
        best_overlap = -1.0
        best_distance = float("inf")
        for index, (orig_start, orig_end, _speaker) in enumerate(original):
            overlap = max(0.0, min(end, orig_end) - max(start, orig_start))
            distance = (
                0.0
                if orig_start <= mid <= orig_end
                else min(abs(mid - orig_start), abs(mid - orig_end))
            )
            if overlap > best_overlap or (
                overlap == best_overlap and distance < best_distance
            ):
                best_overlap = overlap
                best_distance = distance
                best_index = index
        if best_index is not None:
            speaker = original[best_index][2]
            if speaker:
                seg["speaker"] = speaker
                if best_index not in prefixed:
                    seg["text"] = f"{speaker}: {text}"
                    prefixed.add(best_index)
        result.append(seg)
    return result


class MossASR(BaseASR):
    ENGINE_NAME = "MOSS-Transcribe"
    HOME_ENV = "MOSS_ASR_HOME"
    BRIDGE_FILENAME = "video_captioner_bridge.py"

    ALIGNER_HOME_ENV = "QWEN3_ASR_HOME"
    ALIGNER_BRIDGE_FILENAME = "video_captioner_aligner_bridge.py"

    def __init__(
        self,
        audio_path: str,
        language: str = "",
        need_word_time_stamp: bool = False,
        use_cache: bool = False,
        prompt: str = "",
        model_dir: str = "",
        device: str = "cuda",
        aligner_dir: str = "",
        word_timestamps: bool = False,
        keep_speaker: bool = False,
        vad_filter: bool = True,
        vad_threshold: float = 0.4,
        vad_method: str = "silero_v4",
        ff_mdx_kim2: bool = False,
        **kwargs,
    ):
        super().__init__(
            audio_path,
            use_cache=use_cache,
            need_word_time_stamp=need_word_time_stamp,
        )
        self.language = language or ""
        self.need_word_time_stamp = need_word_time_stamp
        self.prompt = prompt or ""
        self.model_dir = model_dir or ""
        self.device = device or "cuda"
        self.aligner_dir = aligner_dir or ""
        self.word_timestamps = bool(word_timestamps)
        self.keep_speaker = bool(keep_speaker)
        self.vad_filter = bool(vad_filter)
        self.vad_threshold = float(vad_threshold)
        self.vad_method = str(getattr(vad_method, "value", vad_method) or "silero_v4")
        self.ff_mdx_kim2 = bool(ff_mdx_kim2)

    def _effective_word_timestamps(self) -> bool:
        return bool(self.need_word_time_stamp or self.word_timestamps)

    def _get_key(self) -> str:
        signature = "|".join(
            [
                self.language,
                self.device,
                self.model_dir,
                self.prompt,
                str(int(self._effective_word_timestamps())),
                self.aligner_dir,
                str(int(self.keep_speaker)),
                str(int(self.vad_filter)),
                f"{self.vad_threshold:.2f}",
                self.vad_method,
                str(int(self.ff_mdx_kim2)),
            ]
        )
        args_hash = hashlib.md5(signature.encode("utf-8")).hexdigest()
        return f"{self.crc32_hex}-{args_hash}"

    def _run(self, callback=None, **kwargs) -> dict:
        transcribe_args: List[str] = []
        worker_fixed_args: List[str] = []
        if self.model_dir:
            transcribe_args.extend(["--model-dir", self.model_dir])
            worker_fixed_args.extend(["--model-dir", self.model_dir])
        if self.device:
            transcribe_args.extend(["--device", self.device])
            worker_fixed_args.extend(["--device", str(self.device)])
        if self.prompt:
            transcribe_args.extend(["--prompt", self.prompt])

        with tempfile.TemporaryDirectory(prefix="vc_moss_run_") as tmp_dir:
            target_audio = self.audio_path
            mapping = None
            if self.vad_filter or self.ff_mdx_kim2:
                if callback:
                    if self.ff_mdx_kim2 and self.vad_filter:
                        message = "正在预处理音频（MDX 人声分离 + VAD 过滤）..."
                    elif self.ff_mdx_kim2:
                        message = "正在预处理音频（MDX 人声分离）..."
                    else:
                        message = "正在预处理音频（VAD 过滤）..."
                    logger.debug("音频预处理：%s", message)
                    callback(2, f"{self.ENGINE_NAME}识别")
                mapping = run_audio_preprocess(
                    audio_path=self.audio_path,
                    output_dir=tmp_dir,
                    vad_filter=self.vad_filter,
                    vad_threshold=self.vad_threshold,
                    vad_method=self.vad_method,
                    ff_mdx_kim2=self.ff_mdx_kim2,
                    device=self.device,
                )
                target_audio = mapping["processed_audio"]

            has_aligner = self._effective_word_timestamps()
            moss_progress_end = 60 if has_aligner else 95
            data = run_engine_bridge(
                engine_name=self.ENGINE_NAME,
                home_env=self.HOME_ENV,
                default_home=str(resolve_moss_asr_home(self.model_dir)),
                bridge_filename=self.BRIDGE_FILENAME,
                audio_path=target_audio,
                language=self.language,
                callback=callback,
                progress_range=(5, moss_progress_end),
                emit_complete=False,
                extra_args=transcribe_args,
                worker_fixed_args=worker_fixed_args,
                worker_request={"prompt": self.prompt},
            )

            if not has_aligner:
                if mapping:
                    data = remap_bridge_segments(data, mapping)
                if callback:
                    callback(100, "识别完成")
                return data

            if not self.aligner_dir or not Path(self.aligner_dir).expanduser().is_dir():
                raise RuntimeError(
                    "找不到 MOSS 单字时间戳使用的对齐模型目录："
                    f"{self.aligner_dir or '(空)'}\n"
                    "请在 MOSS 设置页检查“对齐模型”路径，或关闭“单字时间戳”。"
                )

            segments = data.get("segments") or []
            if not segments:
                if mapping:
                    data = remap_bridge_segments(data, mapping)
                if callback:
                    callback(100, "识别完成")
                return data

            segments_path = Path(tmp_dir) / "segments.json"
            segments_path.write_text(
                json.dumps(segments, ensure_ascii=False), encoding="utf-8"
            )
            aligned = run_engine_bridge(
                engine_name="Qwen3 Forced Aligner",
                home_env=self.ALIGNER_HOME_ENV,
                default_home=str(resolve_qwen3_asr_home(self.aligner_dir)),
                bridge_filename=self.ALIGNER_BRIDGE_FILENAME,
                audio_path=target_audio,
                language="",
                callback=callback,
                progress_range=(60, 95),
                emit_complete=False,
                start_message="",
                done_message="单字时间戳对齐完成",
                extra_args=[
                    "--segments-json",
                    str(segments_path),
                    "--aligner-dir",
                    self.aligner_dir,
                    "--device",
                    self.device,
                ],
                worker_fixed_args=[
                    "--aligner-dir",
                    self.aligner_dir,
                    "--device",
                    str(self.device),
                ],
                worker_request={"segments_json": str(segments_path)},
            )

            aligned_segments = aligned.get("segments") or []
            if aligned_segments:
                if self.keep_speaker:
                    aligned_segments = _prefix_speakers_on_aligned_segments(
                        aligned_segments, segments
                    )
                data = dict(data)
                data["segments"] = aligned_segments
                if self.keep_speaker:
                    data["speakers_applied"] = True
            if mapping:
                data = remap_bridge_segments(data, mapping)
            if callback:
                callback(100, "识别完成")
            return data

    def _make_segments(self, resp_data: Dict[str, Any]) -> List[ASRDataSeg]:
        return segments_from_bridge(resp_data, keep_speaker=self.keep_speaker)