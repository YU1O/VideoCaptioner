from re import S
from typing import List, Dict, Optional
from pathlib import Path
from PyQt5.QtCore import QThread, pyqtSignal, Qt
import queue
import time
from functools import partial


from app.common.config import cfg
from app.core.task_factory import TaskFactory
from app.core.entities import (
    TranscribeTask,
    SubtitleTask,
    TranscriptAndSubtitleTask,
    FullProcessTask,
)
from app.thread.transcript_thread import TranscriptThread
from app.thread.subtitle_thread import SubtitleThread
from app.thread.video_synthesis_thread import VideoSynthesisThread
from app.core.utils.logger import setup_logger
from app.core.entities import BatchTaskType, BatchTaskStatus

logger = setup_logger("batch_process_thread")


class BatchTask:
    def __init__(self, file_path: str, task_type: BatchTaskType):
        self.file_path = file_path
        self.task_type = task_type
        self.status = BatchTaskStatus.WAITING
        self.progress = 0
        self.error_message = ""
        self.current_thread: Optional[QThread] = None
        self.cancel_requested = False
        # 入队时冻结转录配置，批处理中途修改设置不影响已排队任务
        self.transcribe_task: Optional[TranscribeTask] = None


class BatchProcessThread(QThread):
    # 信号定义
    task_progress = pyqtSignal(str, int, str)  # file_path, progress, status
    task_error = pyqtSignal(str, str)  # file_path, error_message
    task_completed = pyqtSignal(str)  # file_path

    def __init__(self):
        super().__init__()
        self.task_queue = queue.Queue()
        self.current_tasks: Dict[str, BatchTask] = {}
        self.max_concurrent_tasks = 1
        self.is_running = False
        self.factory = TaskFactory()
        self.threads = []  # 保存所有创建的线程
        self._hardsub_engines = []

    def _snapshot_transcribe_task(self, task: BatchTask) -> None:
        if task.transcribe_task is not None:
            return
        if task.task_type == BatchTaskType.TRANSCRIBE:
            need_next_task = False
        elif task.task_type in (
            BatchTaskType.TRANS_SUB,
            BatchTaskType.FULL_PROCESS,
        ):
            need_next_task = True
        else:
            return
        task.transcribe_task = self.factory.create_transcribe_task(
            task.file_path, need_next_task=need_next_task
        )

    def add_task(self, task: BatchTask):
        self._snapshot_transcribe_task(task)
        self.task_queue.put(task)
        self.current_tasks[task.file_path] = task
        if not self.isRunning():
            self.is_running = True
            self.start()

    def run(self):
        while self.is_running:
            # 检查是否有正在运行的任务数量是否达到上限
            running_tasks = sum(
                1
                for task in self.current_tasks.values()
                if task.status == BatchTaskStatus.RUNNING
            )

            if running_tasks < self.max_concurrent_tasks:
                try:
                    # 非阻塞方式获取任务
                    task = self.task_queue.get_nowait()
                    self._process_task(task)
                except queue.Empty:
                    time.sleep(0.1)  # 避免CPU过度使用
            else:
                time.sleep(0.1)

    def _process_task(self, batch_task: BatchTask):
        if batch_task.cancel_requested:
            self.current_tasks.pop(batch_task.file_path, None)
            return
        try:
            batch_task.status = BatchTaskStatus.RUNNING
            self.task_progress.emit(
                batch_task.file_path, 0, str(BatchTaskStatus.RUNNING)
            )

            if batch_task.task_type == BatchTaskType.TRANSCRIBE:
                self._handle_transcribe_task(batch_task)
            elif batch_task.task_type == BatchTaskType.SUBTITLE:
                self._handle_subtitle_task(batch_task)
            elif batch_task.task_type == BatchTaskType.TRANS_SUB:
                self._handle_trans_sub_task(batch_task)
            elif batch_task.task_type == BatchTaskType.FULL_PROCESS:
                self._handle_full_process_task(batch_task)
            elif batch_task.task_type == BatchTaskType.HARD_SUB:
                self._handle_hardsub_task(batch_task)

        except Exception as e:
            if batch_task.cancel_requested or not self.is_running:
                logger.info("任务已取消: %s", batch_task.file_path)
                return
            logger.exception(f"处理任务失败: {str(e)}")
            batch_task.status = BatchTaskStatus.FAILED
            batch_task.error_message = str(e)
            self.task_error.emit(batch_task.file_path, str(e))

    def _on_progress_wrapper(self, batch_task: BatchTask, progress: int, message: str):
        """进度信号包装器"""
        if batch_task.cancel_requested:
            return
        self.task_progress.emit(batch_task.file_path, progress, message)

    def _on_error_wrapper(self, batch_task: BatchTask, error: str):
        """错误信号包装器"""
        if batch_task.current_thread in self.threads:
            self.threads.remove(batch_task.current_thread)
        if batch_task.cancel_requested:
            return
        batch_task.status = BatchTaskStatus.FAILED
        batch_task.error_message = error
        self.task_error.emit(batch_task.file_path, error)

    def _on_finished_wrapper(self, batch_task: BatchTask, task=None):
        """完成信号包装器"""
        if batch_task.current_thread in self.threads:
            self.threads.remove(batch_task.current_thread)
        if batch_task.cancel_requested:
            return
        batch_task.status = BatchTaskStatus.COMPLETED
        batch_task.progress = 100
        self.task_completed.emit(batch_task.file_path)

    def _handle_transcribe_task(self, batch_task: BatchTask):
        # self.max_concurrent_tasks = 3
        task = batch_task.transcribe_task or self.factory.create_transcribe_task(
            batch_task.file_path
        )
        thread = TranscriptThread(task)
        batch_task.current_thread = thread

        # 保存线程引用
        self.threads.append(thread)

        thread.progress.connect(
            partial(self._on_progress_wrapper, batch_task), Qt.QueuedConnection
        )
        thread.error.connect(
            partial(self._on_error_wrapper, batch_task), Qt.QueuedConnection
        )
        thread.finished.connect(
            partial(self._on_finished_wrapper, batch_task), Qt.QueuedConnection
        )

        thread.start()

    def _handle_subtitle_task(self, batch_task: BatchTask):
        logger.info(f"开始处理字幕任务: {batch_task.file_path}")

        task = self.factory.create_subtitle_task(batch_task.file_path)
        thread = SubtitleThread(task)
        batch_task.current_thread = thread

        # 保存线程引用
        self.threads.append(thread)

        thread.progress.connect(
            partial(self._on_progress_wrapper, batch_task), Qt.QueuedConnection
        )
        thread.error.connect(
            partial(self._on_error_wrapper, batch_task), Qt.QueuedConnection
        )
        thread.finished.connect(
            partial(self._on_finished_wrapper, batch_task), Qt.QueuedConnection
        )

        thread.start()

    def _handle_trans_sub_task(self, batch_task: BatchTask):
        task = self.factory.create_transcript_and_subtitle_task(batch_task.file_path)
        trans_task = batch_task.transcribe_task or self.factory.create_transcribe_task(
            batch_task.file_path, need_next_task=True
        )
        thread = TranscriptThread(trans_task)
        batch_task.current_thread = thread
        self.current_tasks[batch_task.file_path] = batch_task

        # 保存线程引用
        self.threads.append(thread)

        thread.progress.connect(
            partial(self._on_trans_sub_progress_wrapper, batch_task),
            Qt.QueuedConnection,
        )
        thread.error.connect(
            partial(self._on_error_wrapper, batch_task), Qt.QueuedConnection
        )
        thread.finished.connect(
            partial(self._on_trans_sub_finished_wrapper, batch_task),
            Qt.QueuedConnection,
        )

        thread.start()

    def _on_trans_sub_progress_wrapper(
        self, batch_task: BatchTask, progress: int, message: str
    ):
        """转录+字幕任务进度包装器"""
        if batch_task.cancel_requested:
            return
        progress = progress // 2  # 转录占50%进度
        self.task_progress.emit(batch_task.file_path, progress, message)

    def _on_trans_sub_finished_wrapper(
        self, batch_task: BatchTask, task: TranscribeTask
    ):
        """转录+字幕任务转录完成包装器"""
        if batch_task.current_thread in self.threads:
            self.threads.remove(batch_task.current_thread)
        if batch_task.cancel_requested:
            return

        # 创建字幕任务
        subtitle_task = self.factory.create_subtitle_task(
            task.output_path, batch_task.file_path, need_next_task=True
        )
        thread = SubtitleThread(subtitle_task)
        batch_task.current_thread = thread
        self.current_tasks[batch_task.file_path] = batch_task

        # 保存线程引用
        self.threads.append(thread)

        from functools import partial

        thread.progress.connect(
            partial(self._on_trans_sub_subtitle_progress_wrapper, batch_task),
            Qt.QueuedConnection,
        )
        thread.error.connect(
            partial(self._on_error_wrapper, batch_task), Qt.QueuedConnection
        )
        thread.finished.connect(
            partial(self._on_finished_wrapper, batch_task), Qt.QueuedConnection
        )

        thread.start()

    def _on_trans_sub_subtitle_progress_wrapper(
        self, batch_task: BatchTask, progress: int, message: str
    ):
        """转录+字幕任务字幕进度包装器"""
        progress = 50 + progress // 2  # 字幕处理占后50%进度
        self.task_progress.emit(batch_task.file_path, progress, message)

    def _handle_full_process_task(self, batch_task: BatchTask):
        task = self.factory.create_full_process_task(batch_task.file_path)
        # 首先创建转录任务（使用入队时冻结的配置）
        trans_task = batch_task.transcribe_task or self.factory.create_transcribe_task(
            batch_task.file_path, need_next_task=True
        )
        thread = TranscriptThread(trans_task)
        batch_task.current_thread = thread

        # 保存线程引用
        self.threads.append(thread)

        thread.progress.connect(
            partial(self.on_full_process_progress, batch_task), Qt.QueuedConnection
        )
        thread.error.connect(
            partial(self._on_error_wrapper, batch_task), Qt.QueuedConnection
        )
        thread.finished.connect(
            partial(self.on_full_process_finished, batch_task), Qt.QueuedConnection
        )

        thread.start()

    def on_full_process_progress(
        self, batch_task: BatchTask, progress: int, message: str
    ):
        """处理全流程任务的转录进度"""
        if batch_task.cancel_requested:
            return
        if batch_task.status == BatchTaskStatus.RUNNING:
            progress_value = progress // 3  # 转录占33%进度
            self.task_progress.emit(batch_task.file_path, progress_value, message)

    def on_full_process_finished(self, batch_task: BatchTask, task: TranscribeTask):
        """处理转录完成后开始字幕任务"""
        if batch_task.current_thread in self.threads:
            self.threads.remove(batch_task.current_thread)
        if batch_task.cancel_requested:
            return

        # 转录完成后创建字幕任务
        subtitle_task = self.factory.create_subtitle_task(
            task.output_path,
            batch_task.file_path,
            need_next_task=True,
        )
        thread = SubtitleThread(subtitle_task)
        batch_task.current_thread = thread

        # 保存线程引用
        self.threads.append(thread)

        thread.progress.connect(
            partial(self.on_full_process_subtitle_progress, batch_task),
            Qt.QueuedConnection,
        )
        thread.error.connect(
            partial(self._on_error_wrapper, batch_task), Qt.QueuedConnection
        )
        thread.finished.connect(
            partial(self.on_full_process_subtitle_finished, batch_task),
            Qt.QueuedConnection,
        )

        thread.start()

    def on_full_process_subtitle_progress(
        self, batch_task: BatchTask, progress: int, message: str
    ):
        """处理全流程任务中字幕部分的进度"""
        if batch_task.cancel_requested:
            return
        if batch_task.status == BatchTaskStatus.RUNNING:
            progress_value = 33 + progress // 3  # 字幕处理占中间33%进度
            self.task_progress.emit(batch_task.file_path, progress_value, message)

    def on_full_process_subtitle_finished(
        self, batch_task: BatchTask, video_path: str, subtitle_path: str
    ):
        """处理字幕完成后开始视频合成任务"""
        if batch_task.current_thread in self.threads:
            self.threads.remove(batch_task.current_thread)
        if batch_task.cancel_requested:
            return

        # 字幕完成后创建视频合成任务
        synthesis_task = self.factory.create_synthesis_task(video_path, subtitle_path)
        thread = VideoSynthesisThread(synthesis_task)
        batch_task.current_thread = thread

        # 保存线程引用
        self.threads.append(thread)

        thread.progress.connect(
            partial(self.on_full_process_synthesis_progress, batch_task),
            Qt.QueuedConnection,
        )
        thread.error.connect(
            partial(self._on_error_wrapper, batch_task), Qt.QueuedConnection
        )
        thread.finished.connect(
            partial(self._on_finished_wrapper, batch_task), Qt.QueuedConnection
        )

        thread.start()

    def on_full_process_synthesis_progress(
        self, batch_task: BatchTask, progress: int, message: str
    ):
        """处理全流程任务中视频合成部分的进度"""
        if batch_task.cancel_requested:
            return
        if batch_task.status == BatchTaskStatus.RUNNING:
            progress_value = 66 + progress // 3  # 视频合成占最后34%进度
            self.task_progress.emit(batch_task.file_path, progress_value, message)

    def stop_task(self, file_path: str):
        task = self.current_tasks.pop(file_path, None)
        if task is not None:
            task.cancel_requested = True
            thread = task.current_thread
            if thread is not None and hasattr(thread, "stop"):
                thread.stop()
        # 只从队列中移除这一个文件的任务，不影响其他等待任务
        with self.task_queue.mutex:
            kept = [
                queued
                for queued in self.task_queue.queue
                if getattr(queued, "file_path", None) != file_path
            ]
            removed = len(self.task_queue.queue) - len(kept)
            if removed:
                self.task_queue.queue.clear()
                self.task_queue.queue.extend(kept)
                self.task_queue.unfinished_tasks = max(
                    0, self.task_queue.unfinished_tasks - removed
                )

    def _close_hardsub_engines(self) -> None:
        engines = self._hardsub_engines
        self._hardsub_engines = []
        for engine in engines:
            try:
                engine.close()
            except Exception:
                pass

    def _has_pending_hardsub(self) -> bool:
        with self.task_queue.mutex:
            return any(
                getattr(task, "task_type", None) == BatchTaskType.HARD_SUB
                and not getattr(task, "cancel_requested", False)
                for task in self.task_queue.queue
            )

    def _ensure_hardsub_engines(self):
        from app.core.ocr import create_paddle_ocr_engine

        try:
            workers = int(cfg.get(cfg.paddleOcrWorkers))
        except Exception:
            workers = 2
        workers = 2 if workers >= 2 else 1
        if not self._hardsub_engines:
            cfg_dir = str(cfg.paddleOcrDir.value or "").strip() or None
            device = str(cfg.paddleOcrDevice.value or "gpu:0")
            lang = str(getattr(cfg, "paddleOcrLang", None).value or "ch")
            for _ in range(workers):
                self._hardsub_engines.append(
                    create_paddle_ocr_engine(home=cfg_dir, device=device, lang=lang)
                )
        return list(self._hardsub_engines)

    def _handle_hardsub_task(self, batch_task: BatchTask):
        """批量硬字幕提取：自动检测字幕区，按标准抽帧密度输出 .hardsub.srt。"""
        from app.core.hardsub.config import HardsubConfig, RecognizeMode
        from app.core.hardsub.frames import probe_dimensions
        from app.core.hardsub.pipeline import default_bottom_roi, extract_hardsub
        from app.core.hardsub.region import detect_subtitle_region

        file_path = batch_task.file_path
        engines = self._ensure_hardsub_engines()
        engine = engines[0]

        def cancelled() -> bool:
            return batch_task.cancel_requested or not self.is_running

        try:
            dims = probe_dimensions(file_path)
            if dims is None:
                raise ValueError("无法读取视频信息")
            width, height, _, _ = dims
            roi = default_bottom_roi(width, height)
            font_height = None
            found_region = False
            self.task_progress.emit(file_path, 0, "检测字幕区域")
            try:
                detected = detect_subtitle_region(
                    file_path,
                    engine,
                    sample_count=12,
                    on_progress=lambda pct: self.task_progress.emit(
                        file_path, max(1, min(14, int(pct * 0.14))), "检测字幕区域"
                    ),
                )
            except Exception:
                detected = None
            if cancelled():
                return
            if detected is not None:
                roi = tuple(detected.roi)
                font_height = float(detected.font_height)
                found_region = True

            def _extract(roi_value, manual: bool, fh, progress_offset: int):
                hardsub_cfg = HardsubConfig.from_mode(
                    file_path,
                    mode=RecognizeMode.STANDARD,
                    roi=tuple(roi_value),
                    roi_is_manual=manual,
                    font_height=fh if not manual else None,
                )
                self.task_progress.emit(file_path, progress_offset, "识别硬字幕")
                return extract_hardsub(
                    hardsub_cfg,
                    engines,
                    on_progress=lambda p: self.task_progress.emit(
                        file_path,
                        progress_offset + int(p.percent * (100 - progress_offset) / 100),
                        f"已识别 {p.cue_count} 条",
                    ),
                    should_cancel=cancelled,
                )

            data = _extract(roi, not found_region, font_height, 15)
            if cancelled():
                return
            if not data.has_data() and found_region and self.is_running:
                # 自动区域在动态背景上可能偏掉，兜底用底部默认带做一次无过滤识别
                self.task_progress.emit(file_path, 15, "自动区域未识别到字幕，改用底部默认区域")
                data = _extract(
                    default_bottom_roi(width, height), True, None, 15
                )
                if cancelled():
                    return
            if not data.has_data():
                raise RuntimeError(
                    "未识别到字幕；请检查视频是否有硬字幕，或改用单文件页面手动指定区域"
                )
            output_path = Path(file_path).with_name(
                f"{Path(file_path).stem}.hardsub.srt"
            )
            data.save(str(output_path))
            if cancelled():
                return
            self._on_finished_wrapper(batch_task)
        finally:
            # 队列里没有后续硬字幕任务时释放 OCR 进程，避免后续转录/字幕任务期间占用显存
            if not self.is_running or not self._has_pending_hardsub():
                self._close_hardsub_engines()

    def stop_all(self):
        self.is_running = False
        # 标记所有当前任务取消，避免异步线程的后续回调继续派发下一阶段
        threads = list(self.threads)
        for task in list(self.current_tasks.values()):
            task.cancel_requested = True
            thread = task.current_thread
            if thread is not None and thread not in threads:
                threads.append(thread)
        # 停止所有线程
        for thread in threads:
            if hasattr(thread, "stop"):
                thread.stop()
        for thread in threads:
            try:
                thread.wait()  # 等待线程结束
            except Exception:
                pass
        self.threads.clear()
        self.current_tasks.clear()
        # 清空任务队列
        with self.task_queue.mutex:
            self.task_queue.queue.clear()
