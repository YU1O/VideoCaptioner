# coding=utf-8
"""Qwen3-TTS VoiceDesign JSON-lines 子进程。

使用 C:\\AI\\Qwen3-Audio\\.venv 加载本机 VoiceDesign 模型，不把 PyTorch 装入
VideoCaptioner 运行时。stdout 仅输出协议 JSON，库日志改道 stderr。
"""

from __future__ import annotations

import argparse
import gc
import json
import sys
import traceback
from pathlib import Path
from typing import Optional


def _send(stream, payload: dict) -> None:
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    stream.flush()


class _Runner:
    def __init__(self, home: Path, model_dir: Path, device: str):
        self.home = home
        self.model_dir = model_dir
        self.device = device or "cuda:0"
        self.model = None

    def _load(self):
        if self.model is not None:
            return self.model
        import torch
        from qwen_tts import Qwen3TTSModel

        self.model = Qwen3TTSModel.from_pretrained(
            str(self.model_dir),
            device_map=self.device,
            dtype=torch.bfloat16,
            attn_implementation="flash_attention_2",
        )
        return self.model

    def design(self, payload: dict) -> dict:
        text = str(payload.get("text") or "").strip()
        description = str(payload.get("description") or "").strip()
        language = str(payload.get("language") or "Chinese").strip() or "Chinese"
        output_path = str(payload.get("output_path") or "").strip()
        if not text:
            raise ValueError("试听文本为空")
        if not description:
            raise ValueError("音色描述为空")
        if not output_path:
            raise ValueError("输出路径为空")

        import numpy as np
        import soundfile as sf
        import torch

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.unlink(missing_ok=True)

        model = self._load()
        try:
            wavs, sr = model.generate_voice_design(
                text=text,
                language=language,
                instruct=description,
                temperature=0.9,
                top_p=1.0,
                top_k=50,
                repetition_penalty=1.05,
                max_new_tokens=2048,
            )
        except Exception as exc:  # noqa: BLE001
            is_oom = isinstance(exc, torch.cuda.OutOfMemoryError) or (
                "out of memory" in str(exc).lower()
            )
            if is_oom:
                try:
                    torch.cuda.empty_cache()
                except Exception:
                    pass
                raise RuntimeError(
                    "显存不足：请关闭其他占用显卡的程序后重试"
                ) from exc
            raise
        finally:
            try:
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass

        wav = np.asarray(wavs[0], dtype=np.float32)
        if wav.ndim > 1:
            wav = wav.mean(axis=-1)
        wav = np.clip(wav, -1.0, 1.0)
        sf.write(out, wav, int(sr))
        if not out.is_file() or out.stat().st_size <= 0:
            raise RuntimeError("未生成有效音频文件")
        duration = len(wav) / float(sr) if sr else 0.0
        return {
            "output_path": str(out),
            "duration_ms": int(round(duration * 1000)),
            "sample_rate": int(sr),
        }

    def close(self) -> None:
        self.model = None
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", required=True)
    parser.add_argument("--model", default="")
    parser.add_argument("--device", default="cuda:0")
    args = parser.parse_args()

    home = Path(args.home).expanduser().resolve()
    model_dir = Path(args.model).expanduser().resolve()
    protocol_out = sys.stdout
    sys.stdout = sys.stderr
    if str(home) not in sys.path:
        sys.path.insert(0, str(home))
    try:
        import os

        os.chdir(home)
    except Exception:
        pass

    runner = _Runner(home, model_dir, args.device)
    _send(protocol_out, {"ready": True, "model": str(model_dir)})

    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            request_id = None
            try:
                payload = json.loads(line)
                request_id = payload.get("id")
                action = payload.get("action")
                if action == "ping":
                    _send(protocol_out, {"id": request_id, "ok": True})
                elif action == "design":
                    data = runner.design(payload)
                    _send(protocol_out, {"id": request_id, "ok": True, **data})
                elif action == "shutdown":
                    _send(protocol_out, {"id": request_id, "ok": True})
                    break
                else:
                    raise ValueError(f"未知操作：{action}")
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc(file=sys.stderr)
                _send(
                    protocol_out,
                    {
                        "id": request_id,
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
    finally:
        runner.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
