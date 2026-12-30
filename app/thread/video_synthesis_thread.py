import datetime
import logging

from PyQt5.QtCore import QThread, pyqtSignal

from app.common.config import cfg
from app.core.bk_asr.asr_data import ASRData
from app.core.entities import SynthesisTask
from app.core.utils.logger import setup_logger
from app.core.utils.video_utils import add_subtitles, add_subtitles_with_style

logger = setup_logger("video_synthesis_thread")


class VideoSynthesisThread(QThread):
    finished = pyqtSignal(SynthesisTask)
    progress = pyqtSignal(int, str)
    error = pyqtSignal(str)

    def __init__(self, task: SynthesisTask):
        super().__init__()
        self.task = task
        logger.debug(f"初始化 VideoSynthesisThread，任务: {self.task}")

    def run(self):
        try:
            logger.info(f"\n===========视频合成任务开始===========")
            logger.info(f"时间：{datetime.datetime.now()}")
            video_file = self.task.video_path
            subtitle_file = self.task.subtitle_path
            output_path = self.task.output_path
            config = self.task.synthesis_config
            soft_subtitle = config.soft_subtitle
            need_video = config.need_video
            use_subtitle_style = config.use_subtitle_style

            if not need_video:
                logger.info(f"不需要合成视频，跳过")
                self.progress.emit(100, self.tr("合成完成"))
                self.finished.emit(self.task)
                return

            logger.info(f"开始合成视频: {video_file}")
            self.progress.emit(5, self.tr("正在合成"))

            # 获取视频质量参数
            video_quality = self.task.synthesis_config.video_quality
            crf = video_quality.get_crf()
            preset = video_quality.get_preset()

            if not soft_subtitle and use_subtitle_style:
                asr_data = ASRData.from_subtitle_file(subtitle_file)
                render_layout = asr_data.resolve_layout_from_file(
                    config.subtitle_layout
                )
                add_subtitles_with_style(
                    video_path=video_file,
                    asr_data=asr_data,
                    output_path=output_path,
                    render_mode=config.render_mode,
                    subtitle_layout=render_layout,
                    ass_style=config.ass_style,
                    rounded_style=config.rounded_style,
                    line_gap=getattr(config, "line_gap", 0),
                    crf=crf,
                    preset=preset,
                    progress_callback=self.progress_callback,
                )
            else:
                add_subtitles(
                    video_file,
                    subtitle_file,
                    output_path,
                    crf=crf,
                    preset=preset,
                    soft_subtitle=soft_subtitle,
                    progress_callback=self.progress_callback,
                )

            self.progress.emit(100, self.tr("合成完成"))
            logger.info(f"视频合成完成，保存路径: {output_path}")

            self.finished.emit(self.task)
        except Exception as e:
            logger.exception(f"视频合成失败: {e}")
            self.error.emit(str(e))
            self.progress.emit(100, self.tr("视频合成失败"))

    def progress_callback(self, value, message):
        progress = int(5 + int(value) / 100 * 95)
        logger.debug(f"合成进度: {progress}% - {message}")
        self.progress.emit(progress, str(progress) + "% " + message)
