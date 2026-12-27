# coding=utf-8
"""Silero VAD 与 pyannote segmentation-3.0 VAD 过滤器。"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

from .common import SAMPLE_RATE, create_ort_session, log

# 与本地 faster-whisper-xxl 默认值保持一致
VAD_MIN_SPEECH_DURATION_MS = 250
VAD_MIN_SILENCE_DURATION_MS = 3000
VAD_SPEECH_PAD_MS = 900

VAD_METHOD_ALIASES = {
    "silero_v4_fw": "silero_v4",
    "silero_v5_fw": "silero_v5",
}

# pyannote segmentation-3.0 (PyanNet) 的推理参数：10 秒窗口、1 秒步长、589 帧输出
PYANNOTE_SAMPLE_RATE = 16000
PYANNOTE_WINDOW_SECONDS = 10.0
PYANNOTE_STEP_SECONDS = 1.0
PYANNOTE_WINDOW_SAMPLES = int(PYANNOTE_WINDOW_SECONDS * PYANNOTE_SAMPLE_RATE)
PYANNOTE_STEP_SAMPLES = int(PYANNOTE_STEP_SECONDS * PYANNOTE_SAMPLE_RATE)
PYANNOTE_FRAME_COUNT = 589
PYANNOTE_FRAME_DURATION = PYANNOTE_WINDOW_SECONDS / PYANNOTE_FRAME_COUNT
PYANNOTE_BATCH_SIZE = 8


_PYANNOTE_TORCH_CACHE: Dict[Tuple[str, str], Tuple[Any, Any]] = {}


def _load_pyannote_torch_model(model_path: Path, device: str = "auto"):
    key = (str(model_path), str(device or "auto"))
    cached = _PYANNOTE_TORCH_CACHE.get(key)
    if cached is not None:
        return cached
    from . import pyannote_model

    loaded = pyannote_model.load_pyannote_model(
        model_path, device=device, log=log
    )
    _PYANNOTE_TORCH_CACHE[key] = loaded
    return loaded


def _pyannote_chunk_batches(audio: np.ndarray, batch_size: int = PYANNOTE_BATCH_SIZE):
    """按 10 秒窗口 / 1 秒步长流式生成滑窗批次，避免长音频一次性堆满内存。"""
    length = len(audio)
    win = PYANNOTE_WINDOW_SAMPLES
    step = PYANNOTE_STEP_SAMPLES
    batch_size = max(1, int(batch_size))

    def iter_starts():
        if length >= win:
            full = (length - win) // step + 1
            for i in range(full):
                yield i * step
            if (length - win) % step > 0:
                yield full * step
        else:
            yield 0

    batch: List[np.ndarray] = []
    for start in iter_starts():
        segment = audio[start : start + win]
        if len(segment) < win:
            segment = np.pad(segment, (0, win - len(segment)))
        batch.append(np.asarray(segment, dtype=np.float32))
        if len(batch) >= batch_size:
            yield np.stack(batch).astype(np.float32, copy=False)
            batch = []
    if batch:
        yield np.stack(batch).astype(np.float32, copy=False)


_PYANNOTE_ONNX_CACHE: Dict[Tuple[str, str], Tuple[Any, str]] = {}


def _pyannote_log_probs(
    batches,
    method: str,
    asset_dir: Path,
    device: str = "auto",
) -> np.ndarray:
    outputs: List[np.ndarray] = []
    if method == "pyannote_v3":
        import torch

        model, target = _load_pyannote_torch_model(
            asset_dir / "pyannote_vad_v3.bin", device=device
        )
        with torch.inference_mode():
            for chunk_batch in batches:
                batch = torch.from_numpy(
                    np.ascontiguousarray(chunk_batch)
                ).unsqueeze(1).to(target)
                outputs.append(model(batch).detach().float().cpu().numpy())
    elif method == "pyannote_onnx_v3":
        model_path = asset_dir / "pyannote_vad_v3.onnx"
        cache_key = (str(model_path), str(device or "auto"))
        cached = _PYANNOTE_ONNX_CACHE.get(cache_key)
        if cached is None:
            cached = create_ort_session(
                model_path,
                device=device,
                context="pyannote_onnx_v3",
            )
            _PYANNOTE_ONNX_CACHE[cache_key] = cached
        session, input_name = cached
        for chunk_batch in batches:
            batch = chunk_batch[:, None, :]
            outputs.append(session.run(None, {input_name: batch})[0])
    else:
        raise ValueError(f"Unsupported pyannote VAD method: {method}")
    return np.concatenate(outputs, axis=0)


def _aggregate_pyannote_scores(
    speech_probs: np.ndarray, duration_seconds: float
) -> Tuple[np.ndarray, float]:
    frame_duration = PYANNOTE_FRAME_DURATION
    num_chunks, num_frames = speech_probs.shape

    def closest_frame(t: float) -> int:
        return int(np.rint((t - 0.5 * frame_duration) / frame_duration))

    num_total_frames = (
        closest_frame(
            PYANNOTE_WINDOW_SECONDS
            + (num_chunks - 1) * PYANNOTE_STEP_SECONDS
        )
        + 1
    )
    last_start = closest_frame((num_chunks - 1) * PYANNOTE_STEP_SECONDS)
    num_total_frames = max(num_total_frames, last_start + num_frames)
    scores_sum = np.zeros(num_total_frames, dtype=np.float32)
    weights_sum = np.zeros(num_total_frames, dtype=np.float32)
    hamming = np.hamming(num_frames).astype(np.float32)
    for chunk_index in range(num_chunks):
        start_frame = max(
            0, closest_frame(chunk_index * PYANNOTE_STEP_SECONDS)
        )
        end_frame = min(num_total_frames, start_frame + num_frames)
        count = end_frame - start_frame
        if count <= 0:
            continue
        weights = hamming[:count]
        scores_sum[start_frame:end_frame] += speech_probs[chunk_index, :count] * weights
        weights_sum[start_frame:end_frame] += weights
    averaged = scores_sum / np.maximum(weights_sum, 1e-12)
    valid_frames = min(
        num_total_frames,
        max(1, int(np.ceil(duration_seconds / frame_duration))),
    )
    return averaged[:valid_frames], frame_duration


def _pyannote_regions_from_scores(
    scores: np.ndarray,
    frame_duration: float,
    threshold: float,
    duration_seconds: float,
    length_samples: int,
) -> List[Tuple[int, int]]:
    active = scores > float(threshold)
    raw_runs: List[List[float]] = []
    index = 0
    total = len(active)
    while index < total:
        if not active[index]:
            index += 1
            continue
        end = index + 1
        while end < total and active[end]:
            end += 1
        raw_runs.append(
            [
                index * frame_duration,
                min(end * frame_duration, duration_seconds),
            ]
        )
        index = end

    min_speech = VAD_MIN_SPEECH_DURATION_MS / 1000.0
    runs = [run for run in raw_runs if run[1] - run[0] >= min_speech]
    if not runs:
        return []

    min_silence = VAD_MIN_SILENCE_DURATION_MS / 1000.0
    merged: List[List[float]] = [runs[0][:]]
    for start, end in runs[1:]:
        if start - merged[-1][1] <= min_silence:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])

    pad = VAD_SPEECH_PAD_MS / 1000.0
    padded: List[List[float]] = []
    for start, end in merged:
        start = max(0.0, start - pad)
        end = min(duration_seconds, end + pad)
        if padded and start <= padded[-1][1]:
            padded[-1][1] = max(padded[-1][1], end)
        else:
            padded.append([start, end])

    regions: List[Tuple[int, int]] = []
    for start, end in padded:
        start_sample = max(
            0,
            min(
                int(round(start * PYANNOTE_SAMPLE_RATE)),
                length_samples,
            ),
        )
        end_sample = max(
            start_sample,
            min(
                int(round(end * PYANNOTE_SAMPLE_RATE)),
                length_samples,
            ),
        )
        if end_sample > start_sample:
            regions.append((start_sample, end_sample))
    return regions


def _pyannote_vad_regions(
    audio: np.ndarray,
    method: str,
    threshold: float,
    asset_dir: Path,
    device: str = "auto",
) -> List[Tuple[int, int]]:
    batches = _pyannote_chunk_batches(audio)
    log_probs = _pyannote_log_probs(batches, method, asset_dir, device=device)
    if log_probs.ndim != 3 or log_probs.shape[2] < 2:
        raise RuntimeError(
            f"Unexpected VAD model output shape from {method}: {log_probs.shape}"
        )
    speech_probs = 1.0 - np.exp(log_probs[:, :, 0])
    np.clip(speech_probs, 0.0, 1.0, out=speech_probs)
    duration_seconds = len(audio) / PYANNOTE_SAMPLE_RATE
    scores, frame_duration = _aggregate_pyannote_scores(
        speech_probs, duration_seconds
    )
    return _pyannote_regions_from_scores(
        scores,
        frame_duration,
        threshold,
        duration_seconds,
        len(audio),
    )


_SILERO_CACHE: Dict[Tuple[str, str], Tuple[Any, Any]] = {}


def _load_silero(method: str, asset_dir: Path):
    name = VAD_METHOD_ALIASES.get(method, method)
    if name not in ("silero_v3", "silero_v4", "silero_v5"):
        raise ValueError(
            f"Unsupported VAD method: {method}. Supported: silero_v3, silero_v4, silero_v5, silero_v4_fw"
        )
    vdir = asset_dir / name
    cache_key = (name, str(vdir))
    cached = _SILERO_CACHE.get(cache_key)
    if cached is not None:
        return cached
    utils_path = vdir / "utils_vad.py"
    model_path = vdir / "files" / "silero_vad.onnx"
    if not utils_path.is_file() or not model_path.is_file():
        raise FileNotFoundError(
            f"Silero VAD assets not found for {name}: {vdir}"
        )
    spec = importlib.util.spec_from_file_location(f"vc_silero_{name}", str(utils_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load Silero VAD module: {utils_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    model = module.OnnxWrapper(str(model_path), force_onnx_cpu=True)
    loaded = (module, model)
    _SILERO_CACHE[cache_key] = loaded
    return loaded


def vad_regions(
    audio: np.ndarray,
    method: str,
    threshold: float,
    asset_dir: Path,
    device: str = "auto",
) -> List[Tuple[int, int]]:
    if method in ("pyannote_v3", "pyannote_onnx_v3"):
        return _pyannote_vad_regions(
            audio, method, threshold, asset_dir, device=device
        )

    module, model = _load_silero(method, asset_dir)
    import torch

    audio_t = torch.from_numpy(np.ascontiguousarray(audio, dtype=np.float32))
    timestamps = module.get_speech_timestamps(
        audio_t,
        model,
        threshold=float(threshold),
        sampling_rate=SAMPLE_RATE,
        min_speech_duration_ms=VAD_MIN_SPEECH_DURATION_MS,
        max_speech_duration_s=float("inf"),
        min_silence_duration_ms=VAD_MIN_SILENCE_DURATION_MS,
        speech_pad_ms=VAD_SPEECH_PAD_MS,
    )
    regions: List[Tuple[int, int]] = []
    limit = len(audio)
    for item in timestamps or []:
        try:
            start = int(item.get("start", 0))
            end = int(item.get("end", 0))
        except (TypeError, ValueError):
            continue
        start = max(0, min(start, limit))
        end = max(start, min(end, limit))
        if end > start:
            regions.append((start, end))
    regions.sort()
    return regions