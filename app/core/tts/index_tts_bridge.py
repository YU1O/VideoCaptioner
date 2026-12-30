"""IndexTTS 本地桥接脚本（由 Index-TTS 自己的 .venv 解释器运行）。

通过 stdin/stdout JSON-lines 与 VideoCaptioner 通信；模型按需加载并在进程内复用。
导入 IndexTTS 时的大量日志和进度写到 stderr，不污染 stdout 协议通道。
"""

from __future__ import annotations

import argparse
import gc
import json
import sys
import traceback
from pathlib import Path


def _send(stream, payload: dict) -> None:
    stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
    stream.flush()


def _resolve_device(value: str):
    text = (value or "auto").strip().lower()
    if text in ("", "auto"):
        return None
    if text in ("gpu", "cuda"):
        return "cuda:0"
    if text in ("gpu:0", "cuda:0"):
        return "cuda:0"
    return text


def _guess_lang(text: str) -> str:
    if any("\u3040" <= ch <= "\u30ff" for ch in text):
        return "JA"
    if any("\u4e00" <= ch <= "\u9fff" for ch in text):
        return "ZH"
    return "EN"


def _normalize_lang(lang: str, text: str) -> str:
    value = (lang or "auto").strip().lower()
    mapping = {
        "auto": "",
        "zh": "ZH",
        "zh-cn": "ZH",
        "chinese": "ZH",
        "en": "EN",
        "english": "EN",
        "ja": "JA",
        "jp": "JA",
        "japanese": "JA",
        "es": "ES",
        "ar": "AR",
    }
    if value in mapping:
        return mapping[value] or _guess_lang(text)
    return "ZH"


class _Runner:
    def __init__(self, home: Path, version: str, device: str):
        self.home = home
        self.version = version
        self.device_arg = device
        self.model = None

    def _load(self):
        if self.model is not None:
            return self.model
        import torch

        device_arg = self.device_arg
        if device_arg == "auto":
            device = None
        elif device_arg in ("gpu", "cuda"):
            device = "cuda:0"
        else:
            device = device_arg

        if self.version == "2":
            from indextts.infer_v2 import IndexTTS2

            model_dir = self.home / "checkpoints_2"
            self.model = IndexTTS2(
                cfg_path=str(model_dir / "config.yaml"),
                model_dir=str(model_dir),
                use_fp16=bool(torch.cuda.is_available() and device != "cpu"),
                device=device,
                use_cuda_kernel=False,
                use_deepspeed=False,
                use_qwen_emo=False,
            )
            return self.model

        from indextts.infer_v2_5 import IndexTTS2

        model_dir = self.home / "checkpoints"
        use_bf16 = False
        if torch.cuda.is_available() and device != "cpu":
            try:
                idx = int(device.split(":")[-1]) if device and ":" in device else 0
                use_bf16 = torch.cuda.get_device_capability(idx)[0] >= 8
            except Exception:
                use_bf16 = False
        self.model = IndexTTS2(
            cfg_path=str(model_dir / "config.yaml"),
            model_dir=str(model_dir),
            use_bf16=use_bf16,
            device=device,
            use_cuda_kernel=False,
            use_deepspeed=False,
        )
        return self.model

    def synthesize(self, payload: dict) -> dict:
        text = str(payload.get("text") or "").strip()
        prompt = str(payload.get("prompt_wav") or "").strip()
        output_path = str(payload.get("output_path") or "").strip()
        if not text:
            raise ValueError("配音文本为空")
        if not prompt or not Path(prompt).is_file():
            raise ValueError(f"IndexTTS 参考音频不存在：{prompt}")
        if not output_path:
            raise ValueError("输出路径为空")
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.unlink(missing_ok=True)

        lang = _normalize_lang(str(payload.get("lang") or "auto"), text)
        model = self._load()
        if self.version == "2":
            model.infer(
                spk_audio_prompt=prompt,
                text=text,
                output_path=str(out),
                verbose=False,
            )
        else:
            model.infer(
                spk_audio_prompt=prompt,
                text=text,
                lang=lang,
                output_path=str(out),
                verbose=False,
            )
        if not out.is_file() or out.stat().st_size <= 0:
            raise RuntimeError("IndexTTS 未生成有效音频文件")
        return {"output_path": str(out), "lang": lang, "version": self.version}

    def close(self):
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
    parser.add_argument("--version", choices=["2.5", "2"], default="2.5")
    parser.add_argument("--device", default="auto")
    args = parser.parse_args()

    home = Path(args.home).expanduser().resolve()
    protocol_out = sys.stdout
    sys.stdout = sys.stderr  # 所有库日志改道 stderr
    if str(home) not in sys.path:
        sys.path.insert(0, str(home))
    try:
        import os

        os.chdir(home)
    except Exception:
        pass

    runner = _Runner(home, args.version, args.device)
    _send(protocol_out, {"ready": True, "version": args.version, "home": str(home)})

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
                _send(
                    protocol_out,
                    {"id": request_id, "ok": True, "version": args.version},
                )
            elif action == "synthesize":
                data = runner.synthesize(payload)
                _send(protocol_out, {"id": request_id, "ok": True, **data})
            elif action == "warmup":
                runner._load()
                _send(protocol_out, {"id": request_id, "ok": True, "version": args.version})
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
    runner.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
