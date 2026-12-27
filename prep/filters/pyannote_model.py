# coding=utf-8
"""pyannote segmentation-3.0 (PyanNet) 的 PyTorch 实现。

单独成文件是为了让 audio_prep.py 在只使用 pyannote_onnx_v3 时不必导入 torch。
模型结构与权重加载方式与 pyannote.audio 3.0.0 / asteroid-filterbanks 0.4.0 对齐。
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any, Callable

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

PYANNOTE_SAMPLE_RATE = 16000


class _ParamSincFB(nn.Module):
    """param_sinc_fb.ParamSincFB 的最小实现。"""

    def __init__(
        self,
        n_filters: int = 80,
        kernel_size: int = 251,
        stride: int = 10,
        sample_rate: float = 16000.0,
        min_low_hz: int = 50,
        min_band_hz: int = 50,
    ) -> None:
        super().__init__()
        self.n_filters = n_filters
        self.kernel_size = kernel_size
        self.stride = stride
        self.sample_rate = sample_rate
        self.min_low_hz = min_low_hz
        self.min_band_hz = min_band_hz
        self.half_kernel = kernel_size // 2
        self.cutoff = n_filters // 2
        self.n_feats_out = 2 * self.cutoff

        low_hz = 30.0
        high_hz = sample_rate / 2 - (min_low_hz + min_band_hz)
        mel = np.linspace(
            self._to_mel(low_hz),
            self._to_mel(high_hz),
            n_filters // 2 + 1,
            dtype="float32",
        )
        hz = self._to_hz(mel)
        self.low_hz_ = nn.Parameter(torch.from_numpy(hz[:-1]).view(-1, 1))
        self.band_hz_ = nn.Parameter(torch.from_numpy(np.diff(hz)).view(-1, 1))

        window_ = np.hamming(kernel_size)[: self.half_kernel]
        n_ = 2 * np.pi * (
            torch.arange(-self.half_kernel, 0.0).view(1, -1) / sample_rate
        )
        self.register_buffer("window_", torch.from_numpy(window_).float())
        self.register_buffer("n_", n_)

    @staticmethod
    def _to_mel(hz: Any) -> Any:
        return 2595 * np.log10(1 + hz / 700)

    @staticmethod
    def _to_hz(mel: Any) -> Any:
        return 700 * (10 ** (mel / 2595) - 1)

    def _make_filters(self, low, high, filt_type: str = "cos"):
        band = (high - low)[:, 0]
        ft_low = torch.matmul(low, self.n_)
        ft_high = torch.matmul(high, self.n_)
        if filt_type == "cos":
            bp_left = (
                (torch.sin(ft_high) - torch.sin(ft_low)) / (self.n_ / 2)
            ) * self.window_
            bp_center = 2 * band.view(-1, 1)
            bp_right = torch.flip(bp_left, dims=[1])
        else:
            bp_left = (
                (torch.cos(ft_low) - torch.cos(ft_high)) / (self.n_ / 2)
            ) * self.window_
            bp_center = torch.zeros_like(band.view(-1, 1))
            bp_right = -torch.flip(bp_left, dims=[1])
        band_pass = torch.cat([bp_left, bp_center, bp_right], dim=1)
        band_pass = band_pass / (2 * band[:, None])
        return band_pass.view(self.n_filters // 2, 1, self.kernel_size)

    def filters(self):
        low = self.min_low_hz + torch.abs(self.low_hz_)
        high = torch.clamp(
            low + self.min_band_hz + torch.abs(self.band_hz_),
            self.min_low_hz,
            self.sample_rate / 2,
        )
        cos_filters = self._make_filters(low, high, "cos")
        sin_filters = self._make_filters(low, high, "sin")
        return torch.cat([cos_filters, sin_filters], dim=0)


class _SincEncoder(nn.Module):
    def __init__(self, filterbank: _ParamSincFB) -> None:
        super().__init__()
        self.filterbank = filterbank
        self.stride = filterbank.stride

    def forward(self, waveform):
        return F.conv1d(waveform, self.filterbank.filters(), stride=self.stride)


class _PyanSincNet(nn.Module):
    def __init__(self, stride: int = 10, sample_rate: int = 16000) -> None:
        super().__init__()
        self.stride = stride
        self.wav_norm1d = nn.InstanceNorm1d(1, affine=True)
        self.conv1d = nn.ModuleList()
        self.pool1d = nn.ModuleList()
        self.norm1d = nn.ModuleList()

        self.conv1d.append(
            _SincEncoder(
                _ParamSincFB(
                    80,
                    251,
                    stride=stride,
                    sample_rate=sample_rate,
                    min_low_hz=50,
                    min_band_hz=50,
                )
            )
        )
        self.pool1d.append(nn.MaxPool1d(3, stride=3, padding=0, dilation=1))
        self.norm1d.append(nn.InstanceNorm1d(80, affine=True))

        self.conv1d.append(nn.Conv1d(80, 60, 5, stride=1))
        self.pool1d.append(nn.MaxPool1d(3, stride=3, padding=0, dilation=1))
        self.norm1d.append(nn.InstanceNorm1d(60, affine=True))

        self.conv1d.append(nn.Conv1d(60, 60, 5, stride=1))
        self.pool1d.append(nn.MaxPool1d(3, stride=3, padding=0, dilation=1))
        self.norm1d.append(nn.InstanceNorm1d(60, affine=True))

    def forward(self, waveforms):
        outputs = self.wav_norm1d(waveforms)
        for c, (conv1d, pool1d, norm1d) in enumerate(
            zip(self.conv1d, self.pool1d, self.norm1d)
        ):
            outputs = conv1d(outputs)
            if c == 0:
                outputs = torch.abs(outputs)
            outputs = F.leaky_relu(norm1d(pool1d(outputs)))
        return outputs


class PyanNet(nn.Module):
    """pyannote/segmentation-3.0 的 PyanNet（SincNet + 4 层双向 LSTM + 全连接）。"""

    def __init__(self) -> None:
        super().__init__()
        self.sincnet = _PyanSincNet(stride=10, sample_rate=PYANNOTE_SAMPLE_RATE)
        self.lstm = nn.LSTM(
            60,
            hidden_size=128,
            num_layers=4,
            bidirectional=True,
            dropout=0.5,
            batch_first=True,
        )
        self.linear = nn.ModuleList(
            [nn.Linear(256, 128), nn.Linear(128, 128)]
        )
        self.classifier = nn.Linear(128, 7)

    def forward(self, waveforms):
        outputs = self.sincnet(waveforms)
        outputs = outputs.transpose(1, 2)
        outputs, _ = self.lstm(outputs)
        for linear in self.linear:
            outputs = F.leaky_relu(linear(outputs))
        return F.log_softmax(self.classifier(outputs), dim=-1)


def load_pyannote_model(
    model_path: Path,
    *,
    device: str = "auto",
    log: Callable[[str], None] | None = None,
):
    import torch as _torch

    requested = (device or "auto").strip().lower()
    if requested not in ("auto", "cuda", "cpu"):
        raise ValueError(f"Unsupported VAD device: {device}")
    if not model_path.is_file():
        raise FileNotFoundError(f"pyannote_v3 model not found: {model_path}")

    class _Dummy:
        def __init__(self, *args, **kwargs):
            pass

        def __setstate__(self, state):
            pass

    module_names = [
        "pyannote",
        "pyannote.audio",
        "pyannote.audio.core",
        "pyannote.audio.core.task",
        "pyannote.audio.models",
        "pyannote.audio.models.segmentation",
    ]
    added_modules = []
    for name in module_names:
        if name not in sys.modules:
            sys.modules[name] = types.ModuleType(name)
            added_modules.append(name)
    task_mod = sys.modules["pyannote.audio.core.task"]
    seg_mod = sys.modules["pyannote.audio.models.segmentation"]
    task_mod.Problem = _Dummy
    task_mod.Resolution = _Dummy
    task_mod.Specifications = _Dummy
    seg_mod.PyanNet = _Dummy
    try:
        checkpoint = _torch.load(
            str(model_path), map_location="cpu", weights_only=False
        )
    finally:
        for name in added_modules:
            sys.modules.pop(name, None)

    state_dict = (
        checkpoint.get("state_dict", checkpoint)
        if isinstance(checkpoint, dict)
        else checkpoint
    )
    model = PyanNet()
    model.load_state_dict(state_dict, strict=True)
    model.eval()

    if requested != "cpu" and _torch.cuda.is_available():
        target = _torch.device("cuda:0")
    else:
        if requested == "cuda" and log:
            log(
                "[audio-prep] WARNING: CUDA not available for pyannote_v3; "
                "falling back to CPU"
            )
        target = _torch.device("cpu")
    model.to(target)
    if log:
        log(f"[audio-prep] pyannote_v3 torch device={target}")
    return model, target