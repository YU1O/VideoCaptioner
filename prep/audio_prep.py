# coding=utf-8
"""VideoCaptioner 共享音频预处理：Silero/pyannote VAD 过滤 + MDX-Net Kim_Vocal_2 人声分离。

由 VideoCaptioner 主程序通过子进程调用（Qwen / MOSS 桥接共用）：
  python audio_prep.py --audio in.wav --output-audio out.wav --output-map map.json \
      [--vad-filter] [--vad-threshold 0.4] [--vad-method silero_v4] [--mdx-kim2]

过滤器实现位于 filters/ 子目录；本文件负责输入输出、时间映射、VAD 拼接与 CLI/worker。
输出固定为 16 kHz 单声道 WAV（PCM16）和记录时间映射的 JSON：
chunks = [{"orig_start": s, "orig_end": e, "proc_start": ps, "proc_end": pe}, ...]
时间单位均为秒；主程序根据 chunks 把预处理音频上的时间戳映射回原音频时间轴。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from filters.common import SAMPLE_RATE, log as _log
from filters.mdx import MDX_SAMPLE_RATE, separate_vocals_mdx as _separate_vocals_mdx
from filters.vad import vad_regions as _vad_regions

INSERT_SILENCE_SECONDS = 0.25
# MDX Kim_Vocal_2 需要整段 44.1kHz 立体声做 STFT，长音频内存和耗时不可控；超过 30 分钟直接拒绝。
MDX_MAX_FULL_AUDIO_SECONDS = 1800


def _load_audio_16k(audio_path: Path) -> np.ndarray:
    import librosa

    audio, _ = librosa.load(str(audio_path), sr=SAMPLE_RATE, mono=True)
    audio = np.asarray(audio, dtype=np.float32)
    if audio.ndim > 1:
        audio = audio.mean(axis=0).astype(np.float32)
    return audio


def _build_vad_audio(
    audio: np.ndarray,
    regions: List[Tuple[int, int]],
    gap_samples: int,
) -> Tuple[np.ndarray, List[Dict[str, float]]]:
    pieces: List[np.ndarray] = []
    chunks: List[Dict[str, float]] = []
    pos = 0
    for idx, (start, end) in enumerate(regions):
        if idx > 0 and gap_samples > 0:
            pieces.append(np.zeros(gap_samples, dtype=np.float32))
            pos += gap_samples
        piece = audio[start:end]
        proc_start = pos
        pieces.append(piece)
        pos += len(piece)
        chunks.append(
            {
                "orig_start": round(start / SAMPLE_RATE, 6),
                "orig_end": round(end / SAMPLE_RATE, 6),
                "proc_start": round(proc_start / SAMPLE_RATE, 6),
                "proc_end": round(pos / SAMPLE_RATE, 6),
            }
        )
    if not pieces:
        return np.zeros(0, dtype=np.float32), []
    return np.concatenate(pieces).astype(np.float32), chunks


def preprocess(
    audio_path: Path,
    output_audio: Path,
    output_map: Path,
    *,
    vad_filter: bool = False,
    vad_threshold: float = 0.4,
    vad_method: str = "silero_v4",
    mdx_kim2: bool = False,
    mdx_device: str = "auto",
    vad_device: str = "auto",
    asset_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    import soundfile as sf

    started = time.time()
    asset_dir = Path(asset_dir) if asset_dir else Path(__file__).resolve().parent / "models"

    if mdx_kim2:
        duration_seconds = 0.0
        try:
            info = sf.info(str(audio_path))
            if info.samplerate:
                duration_seconds = float(info.frames) / float(info.samplerate)
        except Exception as exc:
            _log(f"[audio-prep] WARNING: failed to inspect audio duration for MDX guard: {exc}")
        if duration_seconds > MDX_MAX_FULL_AUDIO_SECONDS:
            raise RuntimeError(
                "MDX Kim_Vocal_2 人声分离仅支持不超过 30 分钟的音频，"
                f"当前音频约 {duration_seconds / 60.0:.1f} 分钟。"
                "长音频请关闭 “MDX 人声分离” 后再转写。"
            )
        _log("[audio-prep] running MDX Kim_Vocal_2 vocal separation ...")
        vocals_44k = _separate_vocals_mdx(
            audio_path, asset_dir / "Kim_Vocal_2.onnx", device=mdx_device
        )
        import librosa

        mono_44k = vocals_44k.mean(axis=0).astype(np.float32)
        if len(mono_44k):
            audio = librosa.resample(
                mono_44k, orig_sr=MDX_SAMPLE_RATE, target_sr=SAMPLE_RATE
            ).astype(np.float32)
        else:
            audio = np.zeros(0, dtype=np.float32)
        _log(f"[audio-prep] MDX done in {time.time() - started:.2f}s")
    else:
        audio = _load_audio_16k(audio_path)

    if not np.isfinite(audio).all():
        audio = np.nan_to_num(audio, copy=False)
    if len(audio) == 0:
        raise RuntimeError(f"Input audio is empty: {audio_path}")

    source_duration = len(audio) / SAMPLE_RATE
    vad_applied = bool(vad_filter)
    vad_regions: Optional[List[List[float]]] = None

    if vad_filter:
        vad_started = time.time()
        _log(
            f"[audio-prep] running VAD method={vad_method} threshold={vad_threshold:.2f} ..."
        )
        regions = _vad_regions(
            audio, vad_method, vad_threshold, asset_dir, device=vad_device
        )
        _log(f"[audio-prep] VAD done in {time.time() - vad_started:.2f}s, regions={len(regions)}")
        if regions:
            out_audio, chunks = _build_vad_audio(
                audio, regions, int(round(INSERT_SILENCE_SECONDS * SAMPLE_RATE))
            )
            vad_regions = [
                [round(s / SAMPLE_RATE, 6), round(e / SAMPLE_RATE, 6)]
                for s, e in regions
            ]
            _log(
                f"[audio-prep] VAD kept {len(regions)} speech region(s), "
                f"{source_duration:.2f}s -> {len(out_audio) / SAMPLE_RATE:.2f}s"
            )
        else:
            _log("[audio-prep] WARNING: VAD found no speech; falling back to full audio")
            out_audio = audio
            chunks = [
                {
                    "orig_start": 0.0,
                    "orig_end": round(source_duration, 6),
                    "proc_start": 0.0,
                    "proc_end": round(source_duration, 6),
                }
            ]
    else:
        out_audio = audio
        chunks = [
            {
                "orig_start": 0.0,
                "orig_end": round(source_duration, 6),
                "proc_start": 0.0,
                "proc_end": round(source_duration, 6),
            }
        ]

    output_audio.parent.mkdir(parents=True, exist_ok=True)
    output_map.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(output_audio), out_audio, SAMPLE_RATE, subtype="PCM_16")

    payload: Dict[str, Any] = {
        "source": str(audio_path),
        "processed_audio": str(output_audio),
        "sample_rate": SAMPLE_RATE,
        "duration": round(len(out_audio) / SAMPLE_RATE, 6),
        "source_duration": round(source_duration, 6),
        "mdx_applied": bool(mdx_kim2),
        "vad_applied": vad_applied,
        "vad_method": vad_method if vad_filter else "",
        "vad_threshold": float(vad_threshold) if vad_filter else None,
        "vad_regions": vad_regions,
        "chunks": chunks,
    }
    output_map.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _log(f"[audio-prep] finished in {time.time() - started:.2f}s -> {output_audio}")
    return payload


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="VideoCaptioner shared audio preprocessing (VAD / MDX)"
    )
    parser.add_argument("--audio", default="", help="Input audio path")
    parser.add_argument("--output-audio", default="", help="Output processed WAV path")
    parser.add_argument("--output-map", default="", help="Output timeline map JSON path")
    parser.add_argument("--vad-filter", action="store_true", help="Enable VAD filtering")
    parser.add_argument("--vad-threshold", type=float, default=0.4)
    parser.add_argument("--vad-method", default="silero_v4")
    parser.add_argument(
        "--vad-device",
        choices=["auto", "cuda", "cpu"],
        default="auto",
        help="Device for pyannote VAD inference (auto prefers CUDA, then CPU)",
    )
    parser.add_argument("--mdx-kim2", action="store_true", help="Enable MDX Kim_Vocal_2 vocal separation")
    parser.add_argument(
        "--mdx-device",
        choices=["auto", "cuda", "cpu"],
        default="auto",
        help="Device for MDX ONNX inference (auto prefers CUDA, then CPU)",
    )
    parser.add_argument("--asset-dir", default="", help="Directory containing Kim_Vocal_2.onnx and silero_v*")
    parser.add_argument(
        "--worker",
        action="store_true",
        help="Keep the process alive and process line-delimited JSON requests from stdin",
    )
    return parser.parse_args(argv)


def _worker_loop(args: argparse.Namespace) -> int:
    default_asset_dir = (
        Path(args.asset_dir).expanduser() if args.asset_dir else None
    )
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        request_id = None
        try:
            request = json.loads(line)
            if request.get("shutdown"):
                break
            request_id = request.get("id")
            audio_value = request.get("audio")
            output_audio_value = request.get("output_audio")
            output_map_value = request.get("output_map")
            if not audio_value:
                raise ValueError("Missing audio path")
            if not output_audio_value:
                raise ValueError("Missing output_audio path")
            if not output_map_value:
                raise ValueError("Missing output_map path")
            audio_path = Path(str(audio_value)).expanduser()
            if not audio_path.is_file():
                raise FileNotFoundError(f"Audio not found: {audio_path}")
            request_asset_dir = request.get("asset_dir")
            asset_dir = (
                Path(str(request_asset_dir)).expanduser()
                if request_asset_dir
                else default_asset_dir
            )
            preprocess(
                audio_path=audio_path,
                output_audio=Path(str(output_audio_value)).expanduser(),
                output_map=Path(str(output_map_value)).expanduser(),
                vad_filter=bool(request.get("vad_filter", False)),
                vad_threshold=float(request.get("vad_threshold", 0.4)),
                vad_method=str(request.get("vad_method", "silero_v4")),
                mdx_kim2=bool(request.get("mdx_kim2", False)),
                mdx_device=str(request.get("mdx_device", "auto")),
                vad_device=str(request.get("vad_device", "auto")),
                asset_dir=asset_dir,
            )
            print(
                json.dumps({"id": request_id, "ok": True}, ensure_ascii=False),
                flush=True,
            )
        except Exception as exc:
            traceback.print_exc()
            print(
                json.dumps(
                    {"id": request_id, "ok": False, "error": str(exc)},
                    ensure_ascii=False,
                ),
                flush=True,
            )
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    if args.worker:
        return _worker_loop(args)
    if not args.audio or not args.output_audio or not args.output_map:
        raise ValueError(
            "--audio, --output-audio and --output-map are required in single-shot mode"
        )
    audio_path = Path(args.audio).expanduser()
    if not audio_path.is_file():
        raise FileNotFoundError(f"Audio not found: {audio_path}")
    preprocess(
        audio_path=audio_path,
        output_audio=Path(args.output_audio).expanduser(),
        output_map=Path(args.output_map).expanduser(),
        vad_filter=bool(args.vad_filter),
        vad_threshold=float(args.vad_threshold),
        vad_method=str(args.vad_method),
        mdx_kim2=bool(args.mdx_kim2),
        mdx_device=str(args.mdx_device),
        vad_device=str(args.vad_device),
        asset_dir=Path(args.asset_dir).expanduser() if args.asset_dir else None,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)