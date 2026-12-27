# coding=utf-8
"""音频预处理过滤器公共常量与 ONNX Runtime 工具。"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, List

SAMPLE_RATE = 16000


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def ensure_cuda_dll_path() -> None:
    """Windows 下让 onnxruntime-gpu 能找到 nvidia-* pip 包里的 CUDA/cuDNN DLL。"""
    if os.name != "nt":
        return
    nvidia_root = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    candidates = [
        nvidia_root / "cu13" / "bin" / "x86_64",
        nvidia_root / "cudnn" / "bin",
    ]
    path_parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    changed = False
    for directory in candidates:
        if directory.is_dir() and str(directory) not in path_parts:
            path_parts.insert(0, str(directory))
            changed = True
    if changed:
        os.environ["PATH"] = os.pathsep.join(path_parts)


def create_ort_session(model_path: Path, device: str = "auto", context: str = "ONNX"):
    ensure_cuda_dll_path()
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.inter_op_num_threads = 1
    requested = (device or "auto").strip().lower()
    if requested not in ("auto", "cuda", "cpu"):
        raise ValueError(f"Unsupported device: {device}")
    available = ort.get_available_providers()
    providers: List[Any] = ["CPUExecutionProvider"]
    if requested != "cpu":
        if "CUDAExecutionProvider" in available:
            providers = [
                (
                    "CUDAExecutionProvider",
                    {
                        "device_id": 0,
                        "cudnn_conv_algo_search": "HEURISTIC",
                    },
                ),
                "CPUExecutionProvider",
            ]
        elif requested == "cuda":
            log(
                f"[audio-prep] WARNING: CUDAExecutionProvider not available for {context}; "
                "falling back to CPUExecutionProvider"
            )
    session = ort.InferenceSession(
        str(model_path), providers=providers, sess_options=opts
    )
    active = list(session.get_providers())
    if requested == "cuda" and "CUDAExecutionProvider" not in active:
        log(
            f"[audio-prep] WARNING: CUDAExecutionProvider failed to initialize for {context}; "
            "using CPUExecutionProvider"
        )
    log(f"[audio-prep] {context} onnxruntime providers={active}")
    return session, session.get_inputs()[0].name