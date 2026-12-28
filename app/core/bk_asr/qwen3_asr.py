# coding=utf-8
"""VideoCaptioner 的本地 Qwen3-ASR 后端。

通过子进程调用独立 Qwen3-ASR 项目环境（可通过 QWEN3_ASR_HOME 指定）中的
Qwen3-ASR-1.7B + Qwen3-ForcedAligner-0.6B，不污染 VideoCaptioner 自带的主 Python runtime。
"""

from __future__ import annotations

import hashlib
import tempfile
from typing import Any, Dict, List

from ...common.local_paths import resolve_qwen3_asr_home
from ..utils.logger import setup_logger
from .asr_data import ASRDataSeg
from .base import BaseASR
from .local_bridge import (
    remap_bridge_segments,
    run_audio_preprocess,
    run_engine_bridge,
    segments_from_bridge,
)

logger = setup_logger("qwen3_asr")


class Qwen3ASR(BaseASR):
    ENGINE_NAME = "Qwen3-ASR"
    HOME_ENV = "QWEN3_ASR_HOME"
    BRIDGE_FILENAME = "video_captioner_bridge.py"

    def __init__(
        self,
        audio_path: str,
        language: str = "",
        need_word_time_stamp: bool = False,
        use_cache: bool = False,
        prompt: str = "",
        asr_dir: str = "",
        aligner_dir: str = "",
        device: str = "cuda",
        word_timestamps: bool = False,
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
        self.asr_dir = asr_dir or ""
        self.aligner_dir = aligner_dir or ""
        self.device = device or "cuda"
        self.word_timestamps = bool(word_timestamps)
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
                str(int(self._effective_word_timestamps())),
                self.device,
                self.asr_dir,
                self.aligner_dir,
                self.prompt,
                str(int(self.vad_filter)),
                f"{self.vad_threshold:.2f}",
                self.vad_method,
                str(int(self.ff_mdx_kim2)),
            ]
        )
        args_hash = hashlib.md5(signature.encode("utf-8")).hexdigest()
        return f"{self.crc32_hex}-{args_hash}"

    def _run(self, callback=None, **kwargs) -> dict:
        extra_args: List[str] = []
        worker_fixed_args: List[str] = []
        if self.asr_dir:
            extra_args.extend(["--asr-dir", self.asr_dir])
            worker_fixed_args.extend(["--asr-dir", self.asr_dir])
        if self.aligner_dir:
            extra_args.extend(["--aligner-dir", self.aligner_dir])
            worker_fixed_args.extend(["--aligner-dir", self.aligner_dir])
        if self.device:
            extra_args.extend(["--device", self.device])
            worker_fixed_args.extend(["--device", str(self.device)])
        if self._effective_word_timestamps():
            extra_args.append("--word-timestamps")
        if self.prompt:
            extra_args.extend(["--prompt", self.prompt])

        mapping = None
        with tempfile.TemporaryDirectory(prefix="vc_qwen_prep_") as tmp_dir:
            target_audio = self.audio_path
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

            data = run_engine_bridge(
                engine_name=self.ENGINE_NAME,
                home_env=self.HOME_ENV,
                default_home=str(resolve_qwen3_asr_home(self.asr_dir)),
                bridge_filename=self.BRIDGE_FILENAME,
                audio_path=target_audio,
                language=self.language,
                callback=callback,
                extra_args=extra_args,
                worker_fixed_args=worker_fixed_args,
                worker_request={
                    "prompt": self.prompt,
                    "word_timestamps": self._effective_word_timestamps(),
                },
            )
        if mapping:
            data = remap_bridge_segments(data, mapping)
        return data

    def _make_segments(self, resp_data: Dict[str, Any]) -> List[ASRDataSeg]:
        return segments_from_bridge(resp_data)