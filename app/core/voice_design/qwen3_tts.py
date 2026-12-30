"""本机 Qwen3-TTS VoiceDesign 音色设计引擎。"""

from __future__ import annotations

import atexit
import json
import os
import subprocess
import threading
import uuid
from collections import deque
from pathlib import Path
from typing import Deque, Optional

from app.common.local_paths import resolve_qwen3_tts_home

from .base import (
    ProgressCallback,
    VoiceDesignEngine,
    VoiceDesignEngineInfo,
    VoiceDesignRequest,
    VoiceDesignResult,
)

_NO_WINDOW_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_BRIDGE_SCRIPT = Path(__file__).with_name("qwen3_tts_bridge.py")
_VENV_PYTHON = Path(".venv") / (
    "Scripts/python.exe" if os.name == "nt" else "bin/python"
)
_DEFAULT_MODEL_NAME = "Qwen3-TTS-12Hz-1.7B-VoiceDesign"

QWEN3_TTS_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("中文", "Chinese"),
    ("英语", "English"),
    ("日语", "Japanese"),
    ("韩语", "Korean"),
    ("德语", "German"),
    ("法语", "French"),
    ("俄语", "Russian"),
    ("葡萄牙语", "Portuguese"),
    ("西班牙语", "Spanish"),
    ("意大利语", "Italian"),
    ("自动识别", "Auto"),
)

QWEN3_TTS_INFO = VoiceDesignEngineInfo(
    id="qwen3_tts_voicedesign",
    name="Qwen3-TTS VoiceDesign（本机）",
    description="用自然语言描述想要的音色并生成试听音频；首次使用需加载本地模型（约 30～60 秒）。",
    languages=QWEN3_TTS_LANGUAGES,
    default_language="Chinese",
    example_description=(
        "温柔知性的年轻女声，语速适中，吐字清晰，尾音轻柔，"
        "像在认真讲故事。"
    ),
)


def _tail(text: str, limit: int = 2000) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return "..." + text[-limit:]


def _find_voice_design_model(home: Path) -> Optional[Path]:
    models_dir = home / "models"
    preferred = models_dir / _DEFAULT_MODEL_NAME
    if (preferred / "model.safetensors").is_file():
        return preferred
    if models_dir.is_dir():
        for candidate in sorted(models_dir.iterdir()):
            if (
                candidate.is_dir()
                and "voicedesign" in candidate.name.lower()
                and (candidate / "model.safetensors").is_file()
            ):
                return candidate
    return None


def resolve_qwen3_tts_runtime(
    home: Optional[str | Path] = None,
) -> tuple[Path, Path, Path]:
    """返回 (项目目录, Python 解释器, 模型目录)；缺失时抛 ValueError。"""
    project = resolve_qwen3_tts_home(home).resolve()
    python = project.parent / _VENV_PYTHON
    if not project.is_dir():
        raise ValueError(f"找不到 Qwen3-TTS 项目目录：{project}")
    if not python.is_file():
        raise ValueError(f"找不到 Qwen3-Audio 虚拟环境 Python：{python}")
    model_dir = _find_voice_design_model(project)
    if model_dir is None:
        raise ValueError(
            f"找不到 VoiceDesign 模型（应位于 {project / 'models' / _DEFAULT_MODEL_NAME}）"
        )
    if not (model_dir / "speech_tokenizer" / "model.safetensors").is_file():
        raise ValueError(f"VoiceDesign 模型缺少 speech_tokenizer：{model_dir}")
    if not _BRIDGE_SCRIPT.is_file():
        raise ValueError(f"找不到音色设计桥接脚本：{_BRIDGE_SCRIPT}")
    return project, python, model_dir


class _Qwen3TTSBridge:
    """Qwen3-TTS 音色设计 JSON-lines 子进程客户端。"""

    def __init__(self, home: Optional[str | Path] = None, device: str = "cuda:0"):
        self._home_arg = str(home) if home else None
        self._device = (device or "cuda:0").strip() or "cuda:0"
        self._proc: Optional[subprocess.Popen[str]] = None
        self._lock = threading.RLock()
        self._stderr_tail: Deque[str] = deque(maxlen=160)
        self._stderr_thread: Optional[threading.Thread] = None
        self._loaded_once = False
        atexit.register(self.close)

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def loaded_once(self) -> bool:
        return self._loaded_once

    def _ensure_process(self) -> None:
        if self.is_running:
            return
        if self._proc is not None:
            self._kill_process()
        project, python, model_dir = resolve_qwen3_tts_runtime(self._home_arg)
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["HF_HUB_OFFLINE"] = "1"
        cmd = [
            str(python),
            str(_BRIDGE_SCRIPT),
            "--home",
            str(project),
            "--model",
            str(model_dir),
            "--device",
            self._device,
        ]
        try:
            self._proc = subprocess.Popen(
                cmd,
                cwd=str(project),
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=_NO_WINDOW_FLAGS,
            )
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"启动音色设计桥接失败：{exc}") from exc
        self._stderr_tail.clear()
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            name="qwen3-tts-design-stderr",
            daemon=True,
        )
        self._stderr_thread.start()

    def _drain_stderr(self) -> None:
        stream = self._proc.stderr if self._proc else None
        if stream is None:
            return
        try:
            for line in stream:
                line = line.rstrip("\r\n")
                if line:
                    self._stderr_tail.append(line)
        except Exception:
            pass

    def _stderr_text(self) -> str:
        return "\n".join(self._stderr_tail)

    def design(
        self,
        text: str,
        description: str,
        language: str,
        output_path: str,
    ) -> str:
        with self._lock:
            self._ensure_process()
            proc = self._proc
            assert proc is not None and proc.stdin is not None and proc.stdout is not None
            request_id = uuid.uuid4().hex
            payload = {
                "id": request_id,
                "action": "design",
                "text": text,
                "description": description,
                "language": language,
                "output_path": output_path,
            }
            try:
                proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except Exception as exc:  # noqa: BLE001
                detail = _tail(self._stderr_text())
                self._kill_process()
                raise RuntimeError(
                    f"音色设计桥接请求发送失败：{exc}"
                    + (f"\n{detail}" if detail else "")
                ) from exc

            while True:
                line = proc.stdout.readline()
                if line == "":
                    code = proc.poll()
                    if code is None:
                        try:
                            code = proc.wait(timeout=1)
                        except Exception:
                            code = proc.poll()
                    detail = _tail(self._stderr_text())
                    self._kill_process()
                    raise RuntimeError(
                        f"音色设计桥接进程已退出（退出码 {code}）"
                        + (f"\n{detail}" if detail else "")
                    )
                line = line.strip()
                if not line:
                    continue
                try:
                    resp = json.loads(line)
                except Exception:
                    continue
                if resp.get("id") != request_id:
                    continue
                if not resp.get("ok"):
                    raise RuntimeError(
                        str(resp.get("error") or "音色设计桥接返回失败")
                    )
                self._loaded_once = True
                return str(resp.get("output_path") or output_path)

    def _kill_process(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
        except Exception:
            pass
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            if proc is not None and proc.poll() is None:
                try:
                    if proc.stdin:
                        proc.stdin.write(
                            json.dumps({"action": "shutdown"}) + "\n"
                        )
                        proc.stdin.flush()
                    proc.wait(timeout=3)
                except Exception:
                    pass
            self._kill_process()
            self._loaded_once = False
            try:
                atexit.unregister(self.close)
            except Exception:
                pass


class Qwen3TTSVoiceDesignEngine(VoiceDesignEngine):
    info = QWEN3_TTS_INFO

    def __init__(self, home: Optional[str | Path] = None, device: str = "cuda:0"):
        self._home = home
        self._device = device
        self._bridge: Optional[_Qwen3TTSBridge] = None

    def check_ready(self) -> Optional[str]:
        try:
            resolve_qwen3_tts_runtime(self._home)
        except ValueError as exc:
            return str(exc)
        return None

    def design(
        self,
        request: VoiceDesignRequest,
        progress: Optional[ProgressCallback] = None,
    ) -> VoiceDesignResult:
        text = (request.text or "").strip()
        description = (request.description or "").strip()
        if not text:
            raise ValueError("请填写试听文本")
        if not description:
            raise ValueError("请填写音色描述")
        output = Path(request.output_path).expanduser()
        if not output.suffix:
            output = output.with_suffix(".wav")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.unlink(missing_ok=True)

        if self._bridge is None or not self._bridge.is_running:
            if self._bridge is not None:
                self._bridge.close()
            self._bridge = _Qwen3TTSBridge(self._home, self._device)
        if progress is not None:
            if self._bridge.loaded_once:
                progress("正在生成试听音频…")
            else:
                progress("正在加载音色设计模型并生成试听（首次约 30～60 秒）…")
        path = self._bridge.design(
            text=text,
            description=description,
            language=(request.language or self.info.default_language),
            output_path=str(output),
        )
        if not Path(path).is_file() or Path(path).stat().st_size <= 0:
            raise RuntimeError("音色设计引擎未生成有效音频文件")
        return VoiceDesignResult(
            audio_path=path,
            engine_id=self.info.id,
            message=f"{self.info.name} 已生成试听音频",
        )

    def close(self) -> None:
        bridge = self._bridge
        self._bridge = None
        if bridge is not None:
            bridge.close()
