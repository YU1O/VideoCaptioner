# coding=utf-8
"""MDX-Net Kim_Vocal_2 人声分离过滤器。"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, Tuple

import numpy as np

from .common import create_ort_session, log

MDX_SAMPLE_RATE = 44100

# Kim_Vocal_2.onnx (UVR MDX-Net) 的官方参数（按模型文件 hash 查得）
MDX_N_FFT = 7680
MDX_HOP_LENGTH = 1024
MDX_DIM_F = 3072
MDX_SEGMENT_SIZE = 256
MDX_OVERLAP = 0.25
MDX_COMPENSATE = 1.009


def _torch_stft(mix_tensor, n_fft: int, hop_length: int, dim_f: int):
    """与 UVR MDX STFT 相同的布局：[B, C, 2, freq, time] -> [B, C*2, dim_f, time]。"""
    import torch

    window = torch.hann_window(n_fft, periodic=True)
    batch, channels, time_dim = mix_tensor.shape
    flat = mix_tensor.reshape(-1, time_dim)
    spec = torch.stft(
        flat,
        n_fft=n_fft,
        hop_length=hop_length,
        window=window,
        center=True,
        return_complex=True,
    )
    spec = torch.view_as_real(spec)
    # spec: [B*C, freq, frames, 2]
    perm = spec.permute(0, 3, 1, 2)  # [B*C, 2, freq, frames]
    freq, frames = perm.shape[2], perm.shape[3]
    out = perm.reshape(batch, channels, 2, freq, frames).reshape(
        batch, channels * 2, freq, frames
    )
    return out[..., :dim_f, :]


def _torch_istft(spec_np: np.ndarray, n_fft: int, hop_length: int, dim_f: int):
    import torch

    n_bins = n_fft // 2 + 1
    tensor = torch.from_numpy(np.ascontiguousarray(spec_np)).float()
    batch, channels, freq, frames = tensor.shape
    if freq < n_bins:
        pad = torch.zeros(batch, channels, n_bins - freq, frames, dtype=tensor.dtype)
        tensor = torch.cat([tensor, pad], dim=2)
    rest = tensor.reshape(batch, channels // 2, 2, n_bins, frames).reshape(
        -1, 2, n_bins, frames
    )
    rest = rest.permute(0, 2, 3, 1)  # [B*(C/2), n_bins, frames, 2]
    complex_spec = torch.complex(rest[..., 0], rest[..., 1])
    out = torch.istft(
        complex_spec,
        n_fft=n_fft,
        hop_length=hop_length,
        window=torch.hann_window(n_fft, periodic=True),
        center=True,
    )
    return out.reshape(batch, channels // 2, -1)


_MDX_SESSION_CACHE: Dict[Tuple[str, str], Tuple[Any, str]] = {}


def _load_mdx_session(model_path: Path, device: str = "auto"):
    key = (str(model_path), str(device or "auto"))
    cached = _MDX_SESSION_CACHE.get(key)
    if cached is not None:
        return cached
    loaded = create_ort_session(model_path, device=device, context="MDX")
    _MDX_SESSION_CACHE[key] = loaded
    return loaded


def separate_vocals_mdx(audio_path: Path, model_path: Path, device: str = "auto") -> np.ndarray:
    """返回 44.1 kHz 立体声 vocals，shape [2, N]（float32）。"""
    import librosa
    import torch

    stage_started = time.time()

    if not model_path.is_file():
        raise FileNotFoundError(f"MDX model not found: {model_path}")

    y, _ = librosa.load(str(audio_path), sr=MDX_SAMPLE_RATE, mono=False)
    mix = np.asarray(y, dtype=np.float32)
    if mix.ndim == 1:
        mix = np.stack([mix, mix], axis=0)
    elif mix.ndim == 2 and mix.shape[0] == 1:
        mix = np.repeat(mix, 2, axis=0)
    elif mix.ndim == 2 and mix.shape[0] > 2:
        mix = mix[:2]
    mix = np.ascontiguousarray(mix, dtype=np.float32)

    length = mix.shape[-1]
    if length == 0:
        return np.zeros((2, 0), dtype=np.float32)

    peak = float(np.abs(mix).max())
    work = mix.copy()
    if peak > 0.9:
        work *= 0.9 / peak
    elif not np.isfinite(peak) or peak == 0.0:
        return np.zeros((2, length), dtype=np.float32)

    n_fft = MDX_N_FFT
    hop_length = MDX_HOP_LENGTH
    dim_f = MDX_DIM_F
    trim = n_fft // 2
    chunk_size = hop_length * (MDX_SEGMENT_SIZE - 1)
    gen_size = chunk_size - 2 * trim
    pad = gen_size + trim - (length % gen_size)

    mixture = np.concatenate(
        (
            np.zeros((2, trim), dtype=np.float32),
            work,
            np.zeros((2, pad), dtype=np.float32),
        ),
        axis=1,
    )
    total_len = mixture.shape[-1]
    step = int((1.0 - MDX_OVERLAP) * chunk_size)

    result = np.zeros((1, 2, total_len), dtype=np.float32)
    divider = np.zeros((1, 2, total_len), dtype=np.float32)

    prep_elapsed = time.time() - stage_started
    session, input_name = _load_mdx_session(model_path, device=device)
    session_elapsed = time.time() - stage_started - prep_elapsed
    stft_elapsed = 0.0
    infer_elapsed = 0.0
    istft_elapsed = 0.0
    chunk_count = 0
    with torch.no_grad():
        for start in range(0, total_len, step):
            end = min(start + chunk_size, total_len)
            actual = end - start
            chunk = mixture[:, start:end]
            if actual != chunk_size:
                chunk = np.concatenate(
                    (chunk, np.zeros((2, chunk_size - actual), dtype=np.float32)),
                    axis=1,
                )
            mix_part = torch.from_numpy(np.ascontiguousarray(chunk[None], dtype=np.float32))
            t0 = time.time()
            spec = _torch_stft(mix_part, n_fft, hop_length, dim_f)
            spec[:, :, :3, :] = 0
            stft_elapsed += time.time() - t0
            t0 = time.time()
            pred = session.run(None, {input_name: spec.numpy()})[0]
            infer_elapsed += time.time() - t0
            t0 = time.time()
            tar = _torch_istft(pred, n_fft, hop_length, dim_f).numpy()  # [1, 2, chunk_size]
            istft_elapsed += time.time() - t0
            chunk_count += 1

            window = np.hanning(actual).astype(np.float32)
            window = np.tile(window[None, None, :], (1, 2, 1))
            tar[..., :actual] *= window
            divider[..., start:end] += window
            result[..., start:end] += tar[..., :actual]

    log(
        f"[audio-prep] MDX chunks={chunk_count} prep={prep_elapsed:.2f}s "
        f"session={session_elapsed:.2f}s stft={stft_elapsed:.2f}s "
        f"infer={infer_elapsed:.2f}s istft={istft_elapsed:.2f}s"
    )

    out = result / np.maximum(divider, 1e-8)
    out = out[:, :, trim:-trim]
    out = out[:, :, :length]
    if out.shape[-1] < length:
        out = np.pad(out, ((0, 0), (0, 0), (0, length - out.shape[-1])))
    vocals = out[0].astype(np.float32) * peak
    max_v = float(np.abs(vocals).max()) if vocals.size else 0.0
    if max_v > 0.99:
        vocals *= 0.99 / max_v
    return np.ascontiguousarray(vocals, dtype=np.float32)