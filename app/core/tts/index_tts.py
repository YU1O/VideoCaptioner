"""本地 IndexTTS（克隆）桥接客户端。

不把 PyTorch/IndexTTS 安装进 VideoCaptioner 运行时：使用 Index-TTS 项目自己的
``.venv`` 启动常驻子进程，按需加载模型并复用，JSON-lines 协议逐句合成。
"""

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

from app.common.local_paths import resolve_index_tts_home

from .base import SpeechProviderConfig, SynthesisRequest, SynthesisResult

_NO_WINDOW_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_BRIDGE_SCRIPT = Path(__file__).with_name("index_tts_bridge.py")
_VENV_PYTHON = Path(".venv") / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _tail(text: str, limit: int = 2000) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return "..." + text[-limit:]


def _venv_python(home: Path) -> Path:
    return home / _VENV_PYTHON


def resolve_index_tts_runtime(
    home: Optional[str | Path] = None, version: str = "2.5"
) -> tuple[Path, Path, Path]:
    """返回 (项目目录, Python 解释器, 模型目录)；缺失时抛 ValueError。"""
    project = resolve_index_tts_home(home).resolve()
    python = _venv_python(project)
    model_dir = project / ("checkpoints" if version != "2" else "checkpoints_2")
    module = project / "indextts" / ("infer_v2_5.py" if version != "2" else "infer_v2.py")
    if not project.is_dir():
        raise ValueError(f"找不到 Index-TTS 项目目录：{project}")
    if not python.is_file():
        raise ValueError(f"找不到 Index-TTS 虚拟环境 Python：{python}")
    if not module.is_file():
        raise ValueError(f"找不到 Index-TTS 推理模块：{module}")
    if not (model_dir / "config.yaml").is_file():
        raise ValueError(f"找不到 Index-TTS 模型配置：{model_dir / 'config.yaml'}")
    if not _BRIDGE_SCRIPT.is_file():
        raise ValueError(f"找不到 IndexTTS 桥接脚本：{_BRIDGE_SCRIPT}")
    return project, python, model_dir


def index_tts_ready(home: Optional[str | Path] = None, version: str = "2.5") -> Optional[str]:
    """检查桥接运行条件；就绪返回 None，否则返回原因。"""
    try:
        resolve_index_tts_runtime(home, version)
    except ValueError as exc:
        return str(exc)
    return None


def resolve_index_tts_language(text: str, language: str = "auto") -> str:
    """把界面/配置语言映射到 IndexTTS 的 ZH/EN/JA/ES/AR。"""
    value = (language or "auto").strip().lower()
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
    if value in mapping and mapping[value]:
        return mapping[value]
    if any("\u3040" <= ch <= "\u30ff" for ch in text):
        return "JA"
    if any("\u4e00" <= ch <= "\u9fff" for ch in text):
        return "ZH"
    return "EN"


class IndexTTSBridge:
    """Index-TTS JSON-lines 子进程客户端；同一实例串行请求。"""

    def __init__(
        self,
        home: Optional[str | Path] = None,
        version: str = "2.5",
        device: str = "auto",
        python_exe: Optional[str | Path] = None,
    ) -> None:
        self._home_arg = str(home) if home else None
        self._version = "2" if str(version) == "2" else "2.5"
        self._device = (device or "auto").strip() or "auto"
        self._python_override = str(python_exe) if python_exe else None
        self._proc: Optional[subprocess.Popen[str]] = None
        self._lock = threading.RLock()
        self._closed = False
        self._stderr_tail: Deque[str] = deque(maxlen=160)
        self._stderr_thread: Optional[threading.Thread] = None
        self._project_dir: Optional[Path] = None
        atexit.register(self.close)

    @property
    def version(self) -> str:
        return self._version

    def _resolve(self):
        project = resolve_index_tts_home(self._home_arg).resolve()
        python = Path(self._python_override) if self._python_override else _venv_python(project)
        resolve_index_tts_runtime(project, self._version)
        if not python.is_file():
            raise ValueError(f"找不到 Index-TTS Python 解释器：{python}")
        return project, python

    def _ensure_process(self) -> None:
        if self._closed:
            raise RuntimeError("IndexTTS 桥接已关闭")
        if self._proc is not None and self._proc.poll() is None:
            return
        project, python = self._resolve()
        self._project_dir = project
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        cmd = [
            str(python),
            str(_BRIDGE_SCRIPT),
            "--home",
            str(project),
            "--version",
            self._version,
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
            raise RuntimeError(f"启动 IndexTTS 桥接失败：{exc}") from exc
        self._stderr_tail.clear()
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            name="index-tts-bridge-stderr",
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

    def _request(self, payload: dict) -> dict:
        with self._lock:
            self._ensure_process()
            proc = self._proc
            assert proc is not None and proc.stdin is not None and proc.stdout is not None
            request_id = uuid.uuid4().hex
            body = dict(payload)
            body["id"] = request_id
            try:
                proc.stdin.write(json.dumps(body, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except Exception as exc:  # noqa: BLE001
                detail = _tail(self._stderr_text())
                self._kill_process()
                raise RuntimeError(
                    f"IndexTTS 桥接请求发送失败：{exc}"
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
                        f"IndexTTS 桥接进程已退出（退出码 {code}）"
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
                    raise RuntimeError(str(resp.get("error") or "IndexTTS 桥接返回失败"))
                return resp

    def warmup(self) -> None:
        self._request({"action": "warmup"})

    def synthesize(
        self, text: str, prompt_wav: str, output_path: str, language: str = "auto"
    ) -> str:
        resp = self._request(
            {
                "action": "synthesize",
                "text": text,
                "prompt_wav": prompt_wav,
                "output_path": output_path,
                "lang": language,
            }
        )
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
                    proc.wait(timeout=2)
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
            if self._closed:
                try:
                    atexit.unregister(self.close)
                except Exception:
                    pass
                return
            self._closed = True
            proc = self._proc
            if proc is not None and proc.poll() is None:
                try:
                    if proc.stdin and proc.stdout:
                        req_id = uuid.uuid4().hex
                        proc.stdin.write(
                            json.dumps(
                                {"id": req_id, "action": "shutdown"},
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
                        proc.stdin.flush()
                        proc.wait(timeout=5)
                except Exception:
                    pass
            self._kill_process()
            try:
                atexit.unregister(self.close)
            except Exception:
                pass

    def close_if_idle(self) -> bool:
        """桥接空闲时关闭进程；正在合成时返回 False 不打断。"""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            self.close()
            return True
        finally:
            self._lock.release()


_BRIDGES: dict[tuple[str, str, str], IndexTTSBridge] = {}
_BRIDGES_LOCK = threading.Lock()


def get_index_tts_bridge(
    home: Optional[str | Path] = None,
    version: str = "2.5",
    device: str = "auto",
) -> IndexTTSBridge:
    """按 (项目目录, 版本, 设备) 复用常驻桥接进程。"""
    project = str(resolve_index_tts_home(home).resolve())
    key = (project, "2" if str(version) == "2" else "2.5", (device or "auto").strip())
    with _BRIDGES_LOCK:
        bridge = _BRIDGES.get(key)
        if bridge is None or bridge._closed:
            # 切换模型版本/目录/设备时释放空闲的旧进程，避免多份模型常驻内存/显存
            for other_key, other in list(_BRIDGES.items()):
                if other_key == key:
                    continue
                if other.close_if_idle():
                    _BRIDGES.pop(other_key, None)
            bridge = IndexTTSBridge(project, key[1], key[2])
            _BRIDGES[key] = bridge
        return bridge


class IndexTTSSynthesizer:
    """本地 IndexTTS 声音克隆提供商。"""

    def __init__(self, config: SpeechProviderConfig):
        self.config = config

    def synthesize(self, request: SynthesisRequest) -> SynthesisResult:
        prompt = (request.clone_audio_path or request.voice or self.config.voice or "").strip()
        if not prompt:
            raise ValueError("本地 IndexTTS 需要参考音频（建议 5～15 秒清晰人声）")
        if not Path(prompt).is_file():
            raise ValueError(f"IndexTTS 参考音频不存在：{prompt}")
        text = (request.text or "").strip()
        if not text:
            raise ValueError("配音文本为空")
        lang = resolve_index_tts_language(
            text, request.language or self.config.index_tts_language
        )
        out_path = Path(request.output_path).with_suffix(".wav")
        bridge = get_index_tts_bridge(
            self.config.index_tts_home,
            self.config.index_tts_model_version,
            self.config.index_tts_device,
        )
        actual = bridge.synthesize(text, prompt, str(out_path), lang)
        if not Path(actual).is_file() or Path(actual).stat().st_size <= 0:
            raise RuntimeError("IndexTTS 未生成有效音频文件")
        return SynthesisResult(
            output_path=actual,
            voice=prompt,
            format="wav",
            provider_metadata={"language": lang, "version": bridge.version},
        )
