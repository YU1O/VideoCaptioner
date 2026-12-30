"""通过 C:\\AI\\Paddle-OCR 的 bridge.py 调用本地 PP-OCRv6。

不复制模型、不改动 Paddle-OCR 的虚拟环境：VideoCaptioner 只作为 JSON-lines 客户端，
按需启动并复用一个后台 bridge 进程，把每帧写成临时 PNG 交给桥接识别。
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import tempfile
import threading
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Deque, Optional

import numpy as np
from PIL import Image

from app.common.local_paths import resolve_paddle_ocr_home
from app.core.ocr.base import BBox, OcrEngine, OcrError, OcrLine, bbox_of
from app.core.utils.logger import setup_logger

logger = setup_logger("ocr_paddle_bridge")

DEFAULT_DEVICE = "gpu:0"
DEFAULT_LANG = "ch"
OCR_LANGUAGES = ("ch", "korean")
OCR_LANGUAGE_LABELS = {
    "ch": "中文 / 英文 / 日文（PP-OCRv6）",
    "korean": "韩文（PP-OCRv5）",
}
_NO_WINDOW_FLAGS = (
    getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
)


def _tail(text: str, limit: int = 2000) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return "..." + text[-limit:]


def _venv_python(home: Path) -> Path:
    if os.name == "nt":
        return home / ".venv" / "Scripts" / "python.exe"
    return home / ".venv" / "bin" / "python"


def resolve_paddle_ocr_runtime(
    home: Optional[str | Path] = None,
    python_exe: Optional[str | Path] = None,
) -> tuple[Path, Path, Path]:
    """返回 (项目目录, Python 解释器, bridge.py)；缺失时抛 OcrError。"""
    project = resolve_paddle_ocr_home(home).resolve()
    bridge = project / "bridge.py"
    python = Path(python_exe).expanduser() if python_exe else _venv_python(project)
    if not project.is_dir():
        raise OcrError(f"找不到 Paddle-OCR 项目目录：{project}")
    if not bridge.is_file():
        raise OcrError(f"找不到 Paddle-OCR 桥接脚本：{bridge}")
    if not python.is_file():
        raise OcrError(f"找不到 Paddle-OCR 虚拟环境 Python：{python}")
    return project, python, bridge


def paddle_ocr_ready(
    home: Optional[str | Path] = None,
    python_exe: Optional[str | Path] = None,
) -> Optional[str]:
    """检查桥接运行条件；就绪返回 None，否则返回原因。"""
    try:
        resolve_paddle_ocr_runtime(home, python_exe=python_exe)
    except OcrError as exc:
        return str(exc)
    return None


class PaddleOcrBridgeEngine(OcrEngine):
    """JSON-lines 桥接模式的 PP-OCRv6 引擎。

    - ``device``：``gpu:0`` 或 ``cpu``（与 Paddle-OCR bridge.py 一致）。
    - ``lang``：PP-OCR 语言模型代码，默认 ``ch``（PP-OCRv6，中/英/日文，
      含繁体中文）；``korean`` 使用 PP-OCRv5 模型。
    - 同一实例内串行请求；第一次请求才真正加载模型。
    """

    def __init__(
        self,
        home: Optional[str | Path] = None,
        device: str = DEFAULT_DEVICE,
        python_exe: Optional[str | Path] = None,
        lang: str = DEFAULT_LANG,
    ) -> None:
        self._home_arg = str(home) if home else None
        self._device = (device or DEFAULT_DEVICE).strip() or DEFAULT_DEVICE
        self._lang = (lang or DEFAULT_LANG).strip().lower() or DEFAULT_LANG
        if self._lang not in OCR_LANGUAGES:
            raise OcrError(f"不支持的 OCR 语言：{lang}")
        self._python_override = str(python_exe) if python_exe else None
        self._proc: Optional[subprocess.Popen[str]] = None
        self._lock = threading.RLock()
        self._closed = False
        self._stderr_tail: Deque[str] = deque(maxlen=120)
        self._stderr_thread: Optional[threading.Thread] = None
        self._temp_dir: Optional[Path] = None
        self._frame_path: Optional[Path] = None
        self._project_dir: Optional[Path] = None
        atexit.register(self.close)

    @property
    def name(self) -> str:
        return f"PaddleOCR/PP-OCRv6/{self._lang}/{self._device}"

    def _ensure_process(self) -> None:
        if self._closed:
            raise OcrError("OCR 引擎已关闭")
        if self._proc is not None and self._proc.poll() is None:
            return
        project, python, bridge = resolve_paddle_ocr_runtime(
            self._home_arg, python_exe=self._python_override
        )
        self._project_dir = project
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        cmd = [str(python), str(bridge), "--device", self._device]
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
            raise OcrError(f"启动 Paddle-OCR 桥接失败：{exc}") from exc
        self._stderr_tail.clear()
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            name="paddle-ocr-bridge-stderr",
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

    def _ensure_temp(self) -> Path:
        if self._temp_dir is None or not self._temp_dir.exists():
            self._temp_dir = Path(tempfile.mkdtemp(prefix="vc-paddle-ocr-"))
            self._frame_path = self._temp_dir / "frame.png"
        assert self._frame_path is not None
        return self._frame_path

    def _request(self, payload: dict[str, Any]) -> dict[str, Any]:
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
                raise OcrError(
                    f"Paddle-OCR 桥接请求发送失败：{exc}"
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
                    raise OcrError(
                        f"Paddle-OCR 桥接进程已退出（退出码 {code}）"
                        + (f"\n{detail}" if detail else "")
                    )
                line = line.strip()
                if not line:
                    continue
                try:
                    resp = json.loads(line)
                except Exception:
                    logger.debug("Paddle-OCR bridge 非 JSON 输出：%s", line)
                    continue
                if resp.get("id") != request_id:
                    continue
                if not resp.get("ok"):
                    raise OcrError(str(resp.get("error") or "Paddle-OCR 桥接返回失败"))
                return resp

    def warmup(self) -> None:
        """启动桥接并做一次 health 检查（不触发模型推理）。"""
        with self._lock:
            self._request({"action": "health"})
            if self._project_dir is not None:
                logger.info(
                    "Paddle-OCR 桥接就绪：%s（设备 %s）", self._project_dir, self._device
                )

    def recognize(self, image: np.ndarray) -> list[OcrLine]:
        with self._lock:
            path = self._ensure_temp()
            try:
                arr = np.ascontiguousarray(image[:, :, :3])
                Image.fromarray(arr, mode="RGB").save(
                    path, format="PNG", compress_level=1
                )
            except Exception as exc:  # noqa: BLE001
                raise OcrError(f"保存 OCR 输入帧失败：{exc}") from exc
            resp = self._request(
                {
                    "action": "ocr",
                    "input": str(path),
                    "mode": "ppocr",
                    "device": self._device,
                    "lang": self._lang,
                }
            )
            pages = resp.get("pages") or []
            if not pages:
                return []
            blocks = pages[0].get("blocks") or []
            lines: list[OcrLine] = []
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                text = str(block.get("content") or "").strip()
                bbox = block.get("bbox")
                if not text or not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
                    continue
                try:
                    x0, y0, x1, y1 = (
                        float(bbox[0]),
                        float(bbox[1]),
                        float(bbox[2]),
                        float(bbox[3]),
                    )
                    score = float(block.get("score", 1.0) or 0.0)
                except (TypeError, ValueError):
                    continue
                box = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
                lines.append(OcrLine(text=text, score=score, box=box))
            return lines

    def detect(self, image: np.ndarray) -> list[BBox]:
        """桥接目前只提供完整 OCR；这里用识别结果取框，供区域自动检测使用。"""
        return [bbox_of(line.box) for line in self.recognize(image)]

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
                        proc.wait(timeout=3)
                except Exception:
                    pass
            self._kill_process()
            if self._temp_dir is not None:
                shutil.rmtree(self._temp_dir, ignore_errors=True)
                self._temp_dir = None
                self._frame_path = None
            try:
                atexit.unregister(self.close)
            except Exception:
                pass


def create_paddle_ocr_engine(
    home: Optional[str | Path] = None,
    device: str = DEFAULT_DEVICE,
    lang: str = DEFAULT_LANG,
) -> PaddleOcrBridgeEngine:
    return PaddleOcrBridgeEngine(home=home, device=device, lang=lang)
