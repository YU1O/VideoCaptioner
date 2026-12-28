# coding=utf-8
"""VideoCaptioner 本地引擎的通用子进程桥接辅助。

Qwen/MOSS/对齐模型以及音频预处理都尽量使用常驻 worker 进程：
同一个引擎在模型目录、设备不变时复用已加载的模型；切换引擎/模型/设备时
会先关闭冲突的旧 worker 释放显存，再启动新的 worker。
桥接脚本同时保留单次 CLI 模式，可用环境变量 VIDEO_CAPTIONER_DISABLE_WORKERS=1
强制禁用常驻 worker。
"""

from __future__ import annotations

import atexit
import json
import os
import subprocess
import tempfile
import threading
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from ..utils.logger import setup_logger
from .asr_data import ASRDataSeg

logger = setup_logger("local_asr_bridge")

PREP_HOME_ENV = "VIDEO_CAPTIONER_PREP_HOME"
PREP_DEFAULT_HOME = r"C:\Tools\VideoCaptioner\prep"
PREP_SCRIPT_FILENAME = "audio_prep.py"
_NO_WINDOW_FLAGS = (
    getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
)


def _tail(text: str, limit: int = 2000) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return "..." + text[-limit:]


def _workers_enabled() -> bool:
    disabled = os.environ.get("VIDEO_CAPTIONER_DISABLE_WORKERS", "").strip().lower()
    return disabled not in ("1", "true", "yes", "on")


class _WorkerCrashError(RuntimeError):
    """常驻 worker 进程退出/管道断开时抛出，用于回退单次启动。"""


class _JsonLineWorker:
    """通过 stdin/stdout 行分隔 JSON 与子进程通信的通用 worker 包装器。"""

    def __init__(
        self,
        name: str,
        cmd: List[str],
        cwd: str,
        env: Dict[str, str],
    ) -> None:
        self.name = name
        self._lock = threading.RLock()
        self._stderr_tail: Deque[str] = deque(maxlen=160)
        self._closed = False
        self._proc = subprocess.Popen(
            cmd,
            cwd=cwd,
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
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            name=f"{name}-stderr",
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

    def alive(self) -> bool:
        proc = self._proc
        return proc is not None and not self._closed and proc.poll() is None

    def request(
        self,
        payload: Dict[str, Any],
        progress: Optional[Callable[[int, str], None]] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None or self._closed:
                detail = _tail(self._stderr_text())
                raise _WorkerCrashError(
                    f"{self.name} 进程不可用"
                    + (f"：\n{detail}" if detail else "")
                )
            request_id = uuid.uuid4().hex
            body = dict(payload)
            body["id"] = request_id
            try:
                assert proc.stdin is not None
                proc.stdin.write(json.dumps(body, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except Exception as exc:
                detail = _tail(self._stderr_text())
                self.close(force=True)
                raise _WorkerCrashError(
                    f"{self.name} 请求发送失败：{exc}"
                    + (f"\n{detail}" if detail else "")
                ) from exc

            assert proc.stdout is not None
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
                    self.close(force=True)
                    raise _WorkerCrashError(
                        f"{self.name} 进程已退出（退出码 {code}）"
                        + (f"：\n{detail}" if detail else "")
                    )
                line = line.strip()
                if not line:
                    continue
                try:
                    resp = json.loads(line)
                except Exception:
                    logger.debug("%s worker stdout: %s", self.name, line)
                    continue
                if resp.get("id") != request_id:
                    continue
                if resp.get("ok"):
                    return resp
                if resp.get("progress") is not None and not resp.get("error"):
                    if progress is not None:
                        try:
                            progress(
                                int(resp.get("progress", 0)),
                                str(resp.get("message") or ""),
                            )
                        except Exception as exc:
                            logger.debug(
                                "%s 进度回调异常：%s", self.name, exc
                            )
                    continue
                error = str(resp.get("error") or "未知错误")
                detail = _tail(self._stderr_text())
                raise RuntimeError(
                    f"{self.name} 处理失败：{error}"
                    + (f"\n{detail}" if detail else "")
                )

    def close(self, force: bool = False) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            proc = self._proc
            if proc is None:
                return
            try:
                if proc.poll() is None:
                    try:
                        if proc.stdin:
                            proc.stdin.write(
                                json.dumps({"shutdown": True}) + "\n"
                            )
                            proc.stdin.flush()
                    except Exception:
                        pass
                    try:
                        if proc.stdin:
                            proc.stdin.close()
                    except Exception:
                        pass
                    try:
                        proc.wait(timeout=1 if force else 3)
                    except Exception:
                        proc.terminate()
                        try:
                            proc.wait(timeout=2)
                        except Exception:
                            proc.kill()
            finally:
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    try:
                        if stream:
                            stream.close()
                    except Exception:
                        pass


_ENGINE_WORKERS: Dict[Tuple[Any, ...], _JsonLineWorker] = {}
_PREP_WORKERS: Dict[Tuple[str, str], _JsonLineWorker] = {}
_WORKERS_LOCK = threading.RLock()
# 引擎请求从获取 worker 到收到结果保持原子占用，避免切换引擎时关掉正在使用的 worker
_ENGINE_REQUEST_LOCK = threading.Lock()


def _engine_family(engine_name: str) -> str:
    name = (engine_name or "").lower()
    if "aligner" in name:
        return "aligner"
    if "moss" in name:
        return "moss"
    if "qwen" in name:
        return "qwen"
    return "other"


def _engine_worker_conflicts(
    new_family: str,
    old_family: str,
    new_key: Tuple[Any, ...],
    old_key: Tuple[Any, ...],
) -> bool:
    if new_key == old_key:
        return False
    # 8GB 显存下 Qwen 与 MOSS 不同时常驻；MOSS 可与它自己的对齐 worker 共存。
    if new_family == "qwen":
        return True
    if new_family == "moss":
        return old_family != "aligner"
    if new_family == "aligner":
        return old_family in ("qwen", "aligner")
    return True


def _get_engine_worker(
    *,
    engine_name: str,
    key: Tuple[Any, ...],
    cmd: List[str],
    cwd: str,
    env: Dict[str, str],
) -> _JsonLineWorker:
    family = _engine_family(engine_name)
    with _WORKERS_LOCK:
        existing = _ENGINE_WORKERS.get(key)
        if existing is not None and existing.alive():
            return existing
        if existing is not None:
            _ENGINE_WORKERS.pop(key, None)
            existing.close(force=True)

        for old_key, old_worker in list(_ENGINE_WORKERS.items()):
            old_family = _engine_family(str(old_key[0]))
            if old_key == key:
                continue
            if _engine_worker_conflicts(family, old_family, key, old_key):
                logger.info(
                    "关闭 %s 常驻进程以释放显存（准备启动 %s）",
                    old_worker.name,
                    engine_name,
                )
                _ENGINE_WORKERS.pop(old_key, None)
                old_worker.close(force=True)

        worker = _JsonLineWorker(engine_name, cmd, cwd, env)
        _ENGINE_WORKERS[key] = worker
        logger.info("启动 %s 常驻进程", engine_name)
        return worker


def _get_prep_worker(
    *,
    python_exe: Path,
    prep_script: Path,
    prep_home: Path,
    env: Dict[str, str],
) -> _JsonLineWorker:
    key = (str(python_exe), str(prep_script))
    with _WORKERS_LOCK:
        existing = _PREP_WORKERS.get(key)
        if existing is not None and existing.alive():
            return existing
        if existing is not None:
            _PREP_WORKERS.pop(key, None)
            existing.close(force=True)
        for old_key, old_worker in list(_PREP_WORKERS.items()):
            if old_key != key:
                _PREP_WORKERS.pop(old_key, None)
                old_worker.close(force=True)
        worker = _JsonLineWorker(
            "音频预处理",
            [str(python_exe), str(prep_script), "--worker"],
            str(prep_home),
            env,
        )
        _PREP_WORKERS[key] = worker
        logger.info("启动音频预处理常驻进程")
        return worker


def shutdown_local_workers() -> None:
    """关闭所有常驻 worker；测试或切换任务时也可主动调用。"""
    with _WORKERS_LOCK:
        engine_items = list(_ENGINE_WORKERS.items())
        _ENGINE_WORKERS.clear()
        prep_items = list(_PREP_WORKERS.items())
        _PREP_WORKERS.clear()
    for _, worker in engine_items + prep_items:
        worker.close()


atexit.register(shutdown_local_workers)


def _read_result_file(engine_name: str, output_path: Path, stderr: str = "") -> Dict[str, Any]:
    if not output_path.exists():
        detail = _tail(stderr) or "没有输出结果文件"
        raise RuntimeError(f"{engine_name} 没有返回结果：\n{detail}")
    try:
        return json.loads(output_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError(f"{engine_name} 返回的结果无法解析：{exc}") from exc


def _progress_message(percent: int, message: str = "") -> str:
    """与 FasterWhisper 一致：按钮只显示纯百分比，阶段说明只写日志。"""
    return f"{percent} %"


def _run_engine_single_shot(
    *,
    engine_name: str,
    python_exe: Path,
    bridge_script: Path,
    home: Path,
    env: Dict[str, str],
    audio_path: Any,
    language: str,
    output_path: Path,
    extra_args: Optional[List[str]],
) -> Dict[str, Any]:
    cmd = [
        str(python_exe),
        str(bridge_script),
        "--audio",
        str(audio_path),
        "--output",
        str(output_path),
        "--language",
        language or "",
    ]
    if extra_args:
        cmd.extend(extra_args)

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(home),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=None,
            creationflags=_NO_WINDOW_FLAGS,
        )
    except Exception as exc:
        raise RuntimeError(f"{engine_name} 启动失败：{exc}") from exc

    if proc.returncode != 0:
        detail = _tail(proc.stderr) or _tail(proc.stdout) or "无错误输出"
        logger.error("%s 桥接失败 (rc=%s): %s", engine_name, proc.returncode, detail)
        raise RuntimeError(
            f"{engine_name} 转录失败（退出码 {proc.returncode}）：\n{detail}"
        )
    return _read_result_file(
        engine_name, output_path, proc.stderr or proc.stdout or ""
    )


def _resolve_engine_python(home: Path) -> Path:
    """优先使用项目自己的 .venv；兼容子目录项目共享上一级 .venv 的结构。"""
    own = home / ".venv" / "Scripts" / "python.exe"
    if own.exists():
        return own
    shared = home.parent / ".venv" / "Scripts" / "python.exe"
    if shared.exists():
        return shared
    return own


def run_engine_bridge(
    *,
    engine_name: str,
    home_env: str,
    default_home: str,
    bridge_filename: str,
    audio_path: Any,
    language: str = "",
    callback: Optional[Callable[[int, str], None]] = None,
    extra_args: Optional[List[str]] = None,
    worker_fixed_args: Optional[List[str]] = None,
    worker_request: Optional[Dict[str, Any]] = None,
    progress_range: Tuple[int, int] = (5, 95),
    emit_complete: bool = True,
    start_message: Optional[str] = None,
    done_message: Optional[str] = None,
) -> Dict[str, Any]:
    """使用目标项目自己的 .venv 运行桥接脚本，并读取其 JSON 输出。

    提供 worker_fixed_args 时优先复用常驻 worker；worker 崩溃或禁用时自动回退
    到单次 CLI 启动。
    """
    home = Path(os.environ.get(home_env, default_home)).expanduser()
    python_exe = _resolve_engine_python(home)
    bridge_script = home / bridge_filename

    if not python_exe.exists():
        raise RuntimeError(
            f"找不到 {engine_name} 的 Python 环境：{python_exe}\n"
            f"请确认项目在 {home}，或设置环境变量 {home_env}。"
        )
    if not bridge_script.exists():
        raise RuntimeError(f"找不到 {engine_name} 桥接脚本：{bridge_script}")
    if not isinstance(audio_path, (str, os.PathLike)):
        raise RuntimeError(f"{engine_name} 需要音频文件路径。")

    start_pct = max(0, min(100, int(progress_range[0])))
    end_pct = max(start_pct, min(100, int(progress_range[1])))
    if callback:
        if start_message is None:
            start_text = f"{engine_name}识别"
        else:
            start_text = start_message
        if start_text:
            callback(start_pct, start_text)

    last_progress = [start_pct]

    def _on_progress(percent: int, message: str = "") -> None:
        if not callback:
            return
        try:
            ratio = max(0.0, min(1.0, float(percent) / 100.0))
        except Exception:
            ratio = 0.0
        mapped = int(round(start_pct + (end_pct - start_pct) * ratio))
        mapped = max(mapped, last_progress[0])
        last_progress[0] = mapped
        logger.debug(
            "%s 进度 %s%%：%s", engine_name, mapped, message or ""
        )
        callback(mapped, _progress_message(mapped, message))

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    with tempfile.TemporaryDirectory(prefix="vc_asr_") as tmp_dir:
        output_path = Path(tmp_dir) / "result.json"
        data: Optional[Dict[str, Any]] = None
        use_worker = _workers_enabled() and worker_fixed_args is not None
        if use_worker:
            fixed = [str(item) for item in (worker_fixed_args or [])]
            key: Tuple[Any, ...] = (
                engine_name,
                str(python_exe),
                str(bridge_script),
                tuple(fixed),
            )
            cmd = [
                str(python_exe),
                str(bridge_script),
                *fixed,
                "--worker",
            ]
            request_payload = dict(worker_request or {})
            request_payload["audio"] = str(audio_path)
            request_payload["output"] = str(output_path)
            request_payload["language"] = language or ""
            try:
                with _ENGINE_REQUEST_LOCK:
                    worker = _get_engine_worker(
                        engine_name=engine_name,
                        key=key,
                        cmd=cmd,
                        cwd=str(home),
                        env=env,
                    )
                    worker.request(
                        request_payload,
                        progress=_on_progress if callback else None,
                    )
                    data = _read_result_file(engine_name, output_path)
            except _WorkerCrashError as exc:
                logger.warning(
                    "%s 常驻 worker 不可用，回退单次启动：%s", engine_name, exc
                )
                if output_path.exists():
                    try:
                        output_path.unlink()
                    except Exception:
                        pass
                data = _run_engine_single_shot(
                    engine_name=engine_name,
                    python_exe=python_exe,
                    bridge_script=bridge_script,
                    home=home,
                    env=env,
                    audio_path=audio_path,
                    language=language,
                    output_path=output_path,
                    extra_args=extra_args,
                )
        if data is None:
            data = _run_engine_single_shot(
                engine_name=engine_name,
                python_exe=python_exe,
                bridge_script=bridge_script,
                home=home,
                env=env,
                audio_path=audio_path,
                language=language,
                output_path=output_path,
                extra_args=extra_args,
            )

    if callback:
        final_message = done_message or "识别完成"
        if emit_complete:
            callback(100, final_message)
        elif end_pct > last_progress[0]:
            last_progress[0] = end_pct
            logger.debug(
                "%s 完成阶段 %s%%：%s", engine_name, end_pct, final_message
            )
            callback(end_pct, _progress_message(end_pct, final_message))
    return data


def _resolve_prep_python() -> Path:
    """预处理脚本使用 Qwen 项目 venv；缺失时回退到 MOSS 项目 venv。"""
    candidates: List[Path] = []
    explicit = os.environ.get("VIDEO_CAPTIONER_PREP_PYTHON", "").strip()
    if explicit:
        candidates.append(Path(explicit).expanduser())
    qwen_home = Path(
        os.environ.get("QWEN3_ASR_HOME", r"C:\AI\Qwen3-Audio\ASR")
    ).expanduser()
    moss_home = Path(
        os.environ.get("MOSS_ASR_HOME", r"C:\AI\MOSS-Transcribe-Diarize")
    ).expanduser()
    candidates.append(qwen_home / ".venv" / "Scripts" / "python.exe")
    candidates.append(qwen_home.parent / ".venv" / "Scripts" / "python.exe")
    candidates.append(moss_home / ".venv" / "Scripts" / "python.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise RuntimeError(
        "找不到音频预处理所需的 Python 环境（Qwen/MOSS 的 .venv 均不可用）。"
    )


def _run_prep_single_shot(
    *,
    python_exe: Path,
    prep_script: Path,
    prep_home: Path,
    env: Dict[str, str],
    audio_path: Any,
    processed_wav: Path,
    map_path: Path,
    vad_filter: bool,
    vad_threshold: float,
    vad_method: str,
    ff_mdx_kim2: bool,
    prep_device: str,
) -> None:
    cmd = [
        str(python_exe),
        str(prep_script),
        "--audio",
        str(audio_path),
        "--output-audio",
        str(processed_wav),
        "--output-map",
        str(map_path),
        "--vad-threshold",
        f"{float(vad_threshold):.2f}",
        "--vad-method",
        str(vad_method or "silero_v4"),
        "--vad-device",
        prep_device,
        "--mdx-device",
        prep_device,
    ]
    if vad_filter:
        cmd.append("--vad-filter")
    if ff_mdx_kim2:
        cmd.append("--mdx-kim2")
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(prep_home),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=None,
            creationflags=_NO_WINDOW_FLAGS,
        )
    except Exception as exc:
        raise RuntimeError(f"音频预处理启动失败：{exc}") from exc

    if proc.returncode != 0:
        detail = _tail(proc.stderr) or _tail(proc.stdout) or "无错误输出"
        logger.error("音频预处理失败 (rc=%s): %s", proc.returncode, detail)
        raise RuntimeError(
            f"音频预处理失败（退出码 {proc.returncode}）：\n{detail}"
        )


def run_audio_preprocess(
    *,
    audio_path: Any,
    output_dir: Any,
    vad_filter: bool,
    vad_threshold: float,
    vad_method: str,
    ff_mdx_kim2: bool,
    device: str = "auto",
) -> Optional[Dict[str, Any]]:
    """按需运行共享预处理（MDX 人声分离 / VAD），返回时间映射。

    未开启任何预处理时返回 None；否则复用常驻预处理进程（模型在进程内缓存），
    返回 audio_prep.py 写出的映射 JSON，processed_audio 为临时 WAV 路径。
    """
    if not vad_filter and not ff_mdx_kim2:
        return None

    prep_home = Path(os.environ.get(PREP_HOME_ENV, PREP_DEFAULT_HOME)).expanduser()
    prep_script = prep_home / PREP_SCRIPT_FILENAME
    python_exe = _resolve_prep_python()
    if not prep_script.is_file():
        raise RuntimeError(f"找不到音频预处理脚本：{prep_script}")

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    processed_wav = out_dir / "preprocessed.wav"
    map_path = out_dir / "preprocess_map.json"

    prep_device = "cpu" if str(device or "auto").strip().lower() == "cpu" else "auto"
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    request_payload = {
        "audio": str(audio_path),
        "output_audio": str(processed_wav),
        "output_map": str(map_path),
        "vad_filter": bool(vad_filter),
        "vad_threshold": float(vad_threshold),
        "vad_method": str(vad_method or "silero_v4"),
        "mdx_kim2": bool(ff_mdx_kim2),
        "mdx_device": prep_device,
        "vad_device": prep_device,
    }
    if _workers_enabled():
        try:
            worker = _get_prep_worker(
                python_exe=python_exe,
                prep_script=prep_script,
                prep_home=prep_home,
                env=env,
            )
            worker.request(request_payload)
        except _WorkerCrashError as exc:
            logger.warning(
                "音频预处理常驻 worker 不可用，回退单次启动：%s", exc
            )
            if map_path.exists() or processed_wav.exists():
                for path in (map_path, processed_wav):
                    try:
                        path.unlink()
                    except Exception:
                        pass
            _run_prep_single_shot(
                python_exe=python_exe,
                prep_script=prep_script,
                prep_home=prep_home,
                env=env,
                audio_path=audio_path,
                processed_wav=processed_wav,
                map_path=map_path,
                vad_filter=vad_filter,
                vad_threshold=vad_threshold,
                vad_method=vad_method,
                ff_mdx_kim2=ff_mdx_kim2,
                prep_device=prep_device,
            )
    else:
        _run_prep_single_shot(
            python_exe=python_exe,
            prep_script=prep_script,
            prep_home=prep_home,
            env=env,
            audio_path=audio_path,
            processed_wav=processed_wav,
            map_path=map_path,
            vad_filter=vad_filter,
            vad_threshold=vad_threshold,
            vad_method=vad_method,
            ff_mdx_kim2=ff_mdx_kim2,
            prep_device=prep_device,
        )

    if not map_path.is_file() or not processed_wav.is_file():
        raise RuntimeError("音频预处理没有返回结果：缺少输出文件")
    try:
        mapping = json.loads(map_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError(f"音频预处理映射无法解析：{exc}") from exc
    mapping["processed_audio"] = str(processed_wav)
    return mapping


def _map_processed_time(time_value: float, chunks: List[Dict[str, Any]], is_end: bool) -> float:
    t = float(time_value)
    eps = 1e-6
    for chunk in chunks:
        ps = float(chunk.get("proc_start", 0.0))
        pe = float(chunk.get("proc_end", ps))
        if ps - eps <= t <= pe + eps:
            os_ = float(chunk.get("orig_start", 0.0))
            oe = float(chunk.get("orig_end", os_))
            delta = max(0.0, min(t - ps, pe - ps))
            return os_ + min(delta, max(0.0, oe - os_))
    if not chunks:
        return max(0.0, t)
    first = chunks[0]
    if t < float(first.get("proc_start", 0.0)):
        return float(first.get("orig_start", 0.0))
    last = chunks[-1]
    if t > float(last.get("proc_end", 0.0)):
        return float(last.get("orig_end", 0.0))
    for prev, nxt in zip(chunks, chunks[1:]):
        pe = float(prev.get("proc_end", 0.0))
        ns = float(nxt.get("proc_start", 0.0))
        if pe < t < ns:
            return float(prev.get("orig_end", pe)) if is_end else float(
                nxt.get("orig_start", ns)
            )
    # 理论上不会到这里；兜底按原时间返回
    return max(0.0, t)


def remap_bridge_segments(
    data: Dict[str, Any], mapping: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """把预处理音频上的时间戳映射回原始音频时间轴（单位：秒）。"""
    if not mapping or not isinstance(data, dict):
        return data
    chunks = mapping.get("chunks") or []
    if not chunks:
        return data
    if len(chunks) == 1:
        c = chunks[0]
        if (
            abs(float(c.get("orig_start", 0.0)) - float(c.get("proc_start", 0.0)))
            < 1e-6
            and abs(float(c.get("orig_end", 0.0)) - float(c.get("proc_end", 0.0)))
            < 1e-6
        ):
            return data

    new_data = dict(data)
    new_segments: List[Dict[str, Any]] = []
    for item in (data.get("segments") or []) or []:
        if not isinstance(item, dict):
            continue
        seg = dict(item)
        try:
            start = float(seg.get("start", 0.0))
            end_raw = seg.get("end", start)
            end = float(end_raw) if end_raw is not None else start
        except (TypeError, ValueError):
            continue
        new_start = _map_processed_time(start, chunks, is_end=False)
        new_end = _map_processed_time(max(start, end), chunks, is_end=True)
        if new_end < new_start:
            new_end = new_start
        seg["start"] = round(max(0.0, new_start), 6)
        seg["end"] = round(max(0.0, new_end), 6)
        new_segments.append(seg)
    new_data["segments"] = new_segments
    return new_data


def segments_from_bridge(
    data: Dict[str, Any], *, keep_speaker: bool = False
) -> List[ASRDataSeg]:
    """把桥接 JSON 的 segments（秒）转换成 ASRDataSeg（毫秒）。

    keep_speaker=True 且 segments 带有 speaker 字段时，在文本前添加 "S0: " 形式前缀；
    若上游已经自行加过前缀（speakers_applied=True）则不重复添加。
    """
    result: List[ASRDataSeg] = []
    speakers_applied = bool((data or {}).get("speakers_applied"))
    for item in (data or {}).get("segments", []) or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        if keep_speaker and not speakers_applied:
            speaker = str(item.get("speaker") or "").strip()
            if speaker:
                text = f"{speaker}: {text}"
        try:
            start = float(item.get("start", 0.0))
            end_raw = item.get("end", start)
            end = float(end_raw) if end_raw is not None else start
        except (TypeError, ValueError):
            continue
        start_ms = max(0, int(round(start * 1000)))
        end_ms = max(start_ms, int(round(max(start, end) * 1000)))
        result.append(
            ASRDataSeg(text=text, start_time=start_ms, end_time=end_ms)
        )
    return result