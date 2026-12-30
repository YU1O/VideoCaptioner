"""配音线程与试听线程。"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PyQt5.QtCore import QThread, pyqtSignal

from app.core.dubbing import DubbingPipeline, DubbingTask
from app.core.tts import (
    SpeechProviderConfig,
    SynthesisRequest,
    create_speech_synthesizer,
)


class DubbingThread(QThread):
    finished = pyqtSignal(object)
    progress = pyqtSignal(int, str)
    error = pyqtSignal(str)

    def __init__(self, task: DubbingTask, parent=None):
        super().__init__(parent)
        self.task = task

    def run(self):
        try:
            with tempfile.TemporaryDirectory(prefix="vc-dub-") as work_dir:
                pipeline = DubbingPipeline(self.task.config)
                if self.task.text_content is not None:
                    result = pipeline.run_text(
                        self.task.text_content,
                        self.task.audio_output_path,
                        work_dir=work_dir,
                        callback=lambda pct, msg: self.progress.emit(int(pct), str(msg)),
                    )
                else:
                    result = pipeline.run(
                        self.task.subtitle_path,
                        self.task.audio_output_path,
                        work_dir=work_dir,
                        video_path=self.task.video_path,
                        output_video_path=self.task.video_output_path,
                        text_track=self.task.text_track,
                        callback=lambda pct, msg: self.progress.emit(int(pct), str(msg)),
                    )
            self.task.result = result
            self.finished.emit(self.task)
        except Exception as exc:  # noqa: BLE001
            self.error.emit(str(exc))


class TTSVoicePreviewThread(QThread):
    """用当前提供商和音色合成一句试听文案。"""

    finished = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(
        self,
        config: SpeechProviderConfig,
        text: str,
        *,
        voice: str | None = None,
        clone_audio_path: str | None = None,
        clone_audio_text: str | None = None,
        style_prompt: str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.config = config
        self.text = text
        self.voice = voice
        self.clone_audio_path = clone_audio_path
        self.clone_audio_text = clone_audio_text
        self.style_prompt = style_prompt

    def run(self):
        out_dir: Path | None = None
        try:
            synth = create_speech_synthesizer(self.config)
            out_dir = Path(tempfile.mkdtemp(prefix="vc-tts-preview-"))
            ext = ".wav" if self.config.provider in ("index_tts", "gemini") else ".mp3"
            request = SynthesisRequest(
                text=self.text,
                output_path=str(out_dir / f"preview{ext}"),
                voice=self.voice,
                style_prompt=self.style_prompt or self.config.style_prompt,
                clone_audio_path=self.clone_audio_path,
                clone_audio_text=self.clone_audio_text,
                language=self.config.index_tts_language,
            )
            result = synth.synthesize(request)
            self.finished.emit(result.output_path)
        except Exception as exc:  # noqa: BLE001
            # 失败时不留空的预览临时目录；成功后由界面在下次试听/关闭时清理。
            if out_dir is not None:
                shutil.rmtree(out_dir, ignore_errors=True)
            self.error.emit(str(exc))
