import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.cli import main as cli_main


class FakeSignal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)


class FakeThreadBase:
    def __init__(self, task):
        self.task = task
        self.progress = FakeSignal()
        self.error = FakeSignal()
        self.finished = FakeSignal()
        type(self).instances.append(self)

    @classmethod
    def reset(cls):
        cls.instances = []


class FakeTranscriptThread(FakeThreadBase):
    instances = []

    def run(self):
        self.progress.emit(50, "识别中")
        path = Path(self.task.output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nhello\n", encoding="utf-8"
        )
        self.finished.emit(self.task)


class FakeSubtitleThread(FakeThreadBase):
    instances = []

    def run(self):
        self.progress.emit(50, "处理中")
        path = Path(self.task.output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("subtitle output", encoding="utf-8")
        self.finished.emit(self.task.video_path, self.task.output_path)


class FakeSynthesisThread(FakeThreadBase):
    instances = []

    def run(self):
        self.progress.emit(50, "合成中")
        path = Path(self.task.output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"video")
        self.finished.emit(self.task)


class FakeDownloadThread:
    instances = []

    def __init__(self, url, work_dir):
        self.url = url
        self.work_dir = work_dir
        self.progress = FakeSignal()
        self.download_args = None
        type(self).instances.append(self)

    def download(self, need_subtitle=True, need_thumbnail=False):
        self.download_args = {
            "need_subtitle": need_subtitle,
            "need_thumbnail": need_thumbnail,
        }
        self.progress.emit(50, "下载中")
        root = Path(self.work_dir) / "标题"
        root.mkdir(parents=True, exist_ok=True)
        video = root / "video.mp4"
        subtitle = root / "subtitle" / "sub.srt"
        subtitle.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"v")
        subtitle.write_text("s", encoding="utf-8")
        return str(video), str(subtitle), None, {}


class FakeMediaDownloader:
    instances = []

    def __init__(self, url, target_dir, **kwargs):
        self.url = url
        self.target_dir = target_dir
        self.kwargs = kwargs
        self.download_args = {
            "need_subtitle": kwargs["need_subtitle"],
            "need_thumbnail": kwargs["need_thumbnail"],
        }
        type(self).instances.append(self)

    def run(self):
        self.kwargs["on_progress"](50, "下载中")
        root = Path(self.target_dir) / "标题"
        root.mkdir(parents=True, exist_ok=True)
        video = root / "video.mp4"
        subtitle = root / "subtitle" / "sub.srt"
        subtitle.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"v")
        subtitle.write_text("s", encoding="utf-8")
        return str(video), str(subtitle), None, {}


def _fake_loader(module_name, class_name):
    mapping = {
        ("app.thread.transcript_thread", "TranscriptThread"): FakeTranscriptThread,
        ("app.thread.subtitle_thread", "SubtitleThread"): FakeSubtitleThread,
        (
            "app.thread.video_synthesis_thread",
            "VideoSynthesisThread",
        ): FakeSynthesisThread,
        ("app.thread.video_download_thread", "VideoDownloadThread"): FakeDownloadThread,
    }
    return mapping[(module_name, class_name)]


class CliTests(unittest.TestCase):
    def setUp(self):
        for cls in (
            FakeTranscriptThread,
            FakeSubtitleThread,
            FakeSynthesisThread,
            FakeDownloadThread,
            FakeMediaDownloader,
        ):
            cls.instances.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.video = self.root / "demo.mp4"
        self.video.write_bytes(b"video")
        self.audio = self.root / "demo.mp3"
        self.audio.write_bytes(b"audio")
        self.srt = self.root / "demo.srt"
        self.srt.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nhello\n", encoding="utf-8"
        )

    def _run(self, argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli_main.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_parser_accepts_commands_and_main_flags(self):
        parser = cli_main.build_parser()
        args = parser.parse_args(
            [
                "process",
                "in.mp4",
                "--asr",
                "faster-whisper",
                "--device",
                "auto",
                "--language",
                "en",
                "--format",
                "all",
                "--translator",
                "bing",
                "--target-language",
                "zh-Hans",
                "--subtitle-mode",
                "hard",
                "--render-mode",
                "rounded",
                "--quality",
                "high",
                "--layout",
                "target-above",
                "--no-synthesize",
                "--work-dir",
                "work",
                "-o",
                "out",
            ]
        )
        self.assertEqual(args.command, "process")
        self.assertEqual(args.asr, "faster-whisper")
        self.assertEqual(args.device, "auto")
        self.assertEqual(args.format, "all")
        self.assertEqual(args.translator, "bing")
        self.assertEqual(args.target_language, "zh-Hans")
        self.assertEqual(args.subtitle_mode, "hard")
        self.assertEqual(args.render_mode, "rounded")
        self.assertEqual(args.quality, "high")
        self.assertEqual(args.layout, "target-above")
        self.assertTrue(args.no_synthesize)
        self.assertEqual(args.work_dir, "work")
        self.assertEqual(args.output, "out")

    def test_language_target_and_layout_mapping(self):
        entities, _ = cli_main._load_core()
        self.assertEqual(cli_main._resolve_transcribe_language("auto", entities), "")
        self.assertEqual(cli_main._resolve_transcribe_language("中文", entities), "zh")
        self.assertEqual(cli_main._resolve_transcribe_language("en", entities), "en")
        self.assertEqual(cli_main._resolve_transcribe_language("ja", entities), "ja")
        with self.assertRaises(cli_main.CliError):
            cli_main._resolve_transcribe_language("not-a-language", entities)

        self.assertEqual(
            cli_main._resolve_target_language("zh-Hans", entities),
            entities.TargetLanguageEnum.CHINESE_SIMPLIFIED,
        )
        self.assertEqual(
            cli_main._resolve_target_language("en", entities),
            entities.TargetLanguageEnum.ENGLISH,
        )
        self.assertEqual(
            cli_main._resolve_target_language("日本語", entities),
            entities.TargetLanguageEnum.JAPANESE,
        )
        with self.assertRaises(cli_main.CliError):
            cli_main._resolve_target_language("unknown", entities)

        self.assertEqual(
            cli_main._resolve_layout("target-above", entities),
            entities.SubtitleLayoutEnum.TRANSLATE_ON_TOP,
        )
        self.assertEqual(
            cli_main._resolve_layout("source-only", entities),
            entities.SubtitleLayoutEnum.ONLY_ORIGINAL,
        )
        self.assertEqual(
            cli_main._resolve_layout("仅译文", entities),
            entities.SubtitleLayoutEnum.ONLY_TRANSLATE,
        )

    def test_output_path_resolution(self):
        default = self.root / "demo.srt"
        self.assertEqual(
            cli_main._resolve_output_path(None, default), default
        )
        self.assertEqual(
            cli_main._resolve_output_path(str(self.root), default),
            self.root / "demo.srt",
        )
        self.assertEqual(
            cli_main._resolve_output_path(str(self.root / "newdir"), default),
            self.root / "newdir" / "demo.srt",
        )
        self.assertEqual(
            cli_main._resolve_output_path(
                str(self.root / "out.ass"), default, cli_main.SUBTITLE_OUTPUT_EXTS
            ),
            self.root / "out.ass",
        )
        with self.assertRaises(cli_main.CliError):
            cli_main._resolve_output_path(
                str(self.root / "out.xyz"), default, cli_main.VIDEO_OUTPUT_EXTS
            )

    def test_transcribe_command_applies_overrides_and_infers_format(self):
        out = self.root / "transcribed.ass"
        with patch.object(cli_main, "_load_thread", side_effect=_fake_loader):
            code, stdout, stderr = self._run(
                [
                    "transcribe",
                    str(self.video),
                    "--asr",
                    "faster-whisper",
                    "--language",
                    "en",
                    "--device",
                    "auto",
                    "-o",
                    str(out),
                ]
            )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stderr, "")
        self.assertEqual(len(FakeTranscriptThread.instances), 1)
        task = FakeTranscriptThread.instances[0].task
        entities, _ = cli_main._load_core()
        self.assertEqual(
            task.transcribe_config.transcribe_model,
            entities.TranscribeModelEnum.FASTER_WHISPER,
        )
        self.assertEqual(task.transcribe_config.transcribe_language, "en")
        self.assertEqual(task.transcribe_config.faster_whisper_device, "auto")
        self.assertEqual(
            task.transcribe_config.output_format,
            entities.TranscribeOutputFormatEnum.ASS,
        )
        self.assertEqual(Path(task.output_path), out)
        self.assertTrue(out.exists())
        self.assertIn(f"输出: {out}", stdout)
        self.assertIn("50%", stdout)

    def test_transcribe_device_rejected_for_non_local_model(self):
        with patch.object(cli_main, "_load_thread", side_effect=_fake_loader):
            code, stdout, stderr = self._run(
                [
                    "transcribe",
                    str(self.video),
                    "--asr",
                    "bijian",
                    "--device",
                    "auto",
                ]
            )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("--device 仅适用于", stderr)
        self.assertEqual(FakeTranscriptThread.instances, [])

    def test_subtitle_command_flags_and_conflict(self):
        out = self.root / "translated.srt"
        with patch.object(cli_main, "_load_thread", side_effect=_fake_loader):
            code, stdout, stderr = self._run(
                [
                    "subtitle",
                    str(self.srt),
                    "--translator",
                    "bing",
                    "--target-language",
                    "en",
                    "--no-optimize",
                    "--no-split",
                    "--layout",
                    "target-above",
                    "-o",
                    str(out),
                ]
            )
        self.assertEqual(code, 0, stderr)
        task = FakeSubtitleThread.instances[0].task
        entities, _ = cli_main._load_core()
        config = task.subtitle_config
        self.assertEqual(
            config.translator_service, entities.TranslatorServiceEnum.BING
        )
        self.assertEqual(config.target_language, entities.TargetLanguageEnum.ENGLISH.value)
        self.assertTrue(config.need_translate)
        self.assertFalse(config.need_optimize)
        self.assertFalse(config.need_split)
        self.assertEqual(
            config.subtitle_layout, entities.SubtitleLayoutEnum.TRANSLATE_ON_TOP.value
        )
        self.assertEqual(Path(task.output_path), out)
        self.assertTrue(out.exists())
        self.assertIn(f"输出: {out}", stdout)

        code, stdout, stderr = self._run(
            [
                "subtitle",
                str(self.srt),
                "--translator",
                "bing",
                "--no-translate",
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("不能同时使用", stderr)

    def test_synthesize_command_flags(self):
        out = self.root / "styled.mp4"
        fake_cfg = SimpleNamespace(
            subtitle_style_name=SimpleNamespace(value="default"),
            use_subtitle_style=SimpleNamespace(value=False),
        )
        with patch.object(cli_main, "_load_thread", side_effect=_fake_loader), patch.object(
            cli_main, "_load_cfg", return_value=fake_cfg
        ):
            code, stdout, stderr = self._run(
                [
                    "synthesize",
                    str(self.video),
                    "-s",
                    str(self.srt),
                    "--subtitle-mode",
                    "hard",
                    "--quality",
                    "high",
                    "--render-mode",
                    "rounded",
                    "--layout",
                    "target-only",
                    "-o",
                    str(out),
                ]
            )
        self.assertEqual(code, 0, stderr)
        task = FakeSynthesisThread.instances[0].task
        entities, _ = cli_main._load_core()
        config = task.synthesis_config
        self.assertFalse(config.soft_subtitle)
        self.assertTrue(config.use_subtitle_style)
        self.assertEqual(config.video_quality, entities.VideoQualityEnum.HIGH)
        self.assertEqual(
            config.render_mode, entities.SubtitleRenderModeEnum.ROUNDED_BG
        )
        self.assertEqual(config.subtitle_layout, entities.SubtitleLayoutEnum.ONLY_TRANSLATE)
        self.assertIsNotNone(config.rounded_style)
        self.assertEqual(Path(task.output_path), out)
        self.assertTrue(out.exists())
        self.assertIn(f"输出: {out}", stdout)

    def test_process_full_pipeline(self):
        work_dir = self.root / "work"
        out = self.root / "final.mp4"
        with patch.object(cli_main, "_load_thread", side_effect=_fake_loader):
            code, stdout, stderr = self._run(
                [
                    "process",
                    str(self.video),
                    "--no-translate",
                    "--no-optimize",
                    "--no-split",
                    "--subtitle-mode",
                    "soft",
                    "--work-dir",
                    str(work_dir),
                    "-o",
                    str(out),
                ]
            )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(FakeTranscriptThread.instances), 1)
        self.assertEqual(len(FakeSubtitleThread.instances), 1)
        self.assertEqual(len(FakeSynthesisThread.instances), 1)
        t_task = FakeTranscriptThread.instances[0].task
        self.assertTrue(t_task.need_next_task)
        self.assertFalse(t_task.transcribe_config.need_word_time_stamp)
        self.assertTrue(Path(t_task.output_path).is_relative_to(work_dir))
        s_task = FakeSubtitleThread.instances[0].task
        self.assertTrue(s_task.need_next_task)
        self.assertTrue(s_task.output_path.endswith(".ass"))
        v_task = FakeSynthesisThread.instances[0].task
        self.assertTrue(v_task.synthesis_config.soft_subtitle)
        self.assertFalse(v_task.synthesis_config.use_subtitle_style)
        self.assertEqual(Path(v_task.output_path), out)
        self.assertTrue(out.exists())
        self.assertIn(f"输出: {out}", stdout)

    def test_process_audio_skips_synthesis(self):
        work_dir = self.root / "work-audio"
        with patch.object(cli_main, "_load_thread", side_effect=_fake_loader):
            code, stdout, stderr = self._run(
                [
                    "process",
                    str(self.audio),
                    "--no-translate",
                    "--no-optimize",
                    "--no-split",
                    "--work-dir",
                    str(work_dir),
                ]
            )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(FakeTranscriptThread.instances), 1)
        self.assertEqual(len(FakeSubtitleThread.instances), 1)
        self.assertEqual(FakeSynthesisThread.instances, [])
        self.assertIn("跳过视频合成", stderr)
        self.assertIn("输出:", stdout)

    def test_download_command(self):
        dl_dir = self.root / "downloads"
        with patch(
            "app.core.download.media.MediaDownloader", FakeMediaDownloader
        ) as downloader_cls:
            code, stdout, stderr = self._run(
                ["download", "https://example.com/video", "-o", str(dl_dir)]
            )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(len(FakeMediaDownloader.instances), 1)
        instance = FakeMediaDownloader.instances[0]
        self.assertEqual(instance.url, "https://example.com/video")
        self.assertEqual(Path(instance.target_dir), dl_dir.resolve())
        self.assertEqual(
            instance.download_args,
            {"need_subtitle": True, "need_thumbnail": False},
        )
        self.assertTrue(dl_dir.exists())
        self.assertIn("视频:", stdout)
        self.assertIn("字幕:", stdout)

    def test_thread_error_returns_nonzero(self):
        class ErrorThread(FakeThreadBase):
            instances = []

            def run(self):
                self.progress.emit(10, "出错中")
                self.error.emit("模拟失败")

        with patch.object(
            cli_main, "_load_thread", return_value=ErrorThread
        ):
            code, stdout, stderr = self._run(["transcribe", str(self.video)])
        self.assertEqual(code, 1)
        self.assertIn("转录失败: 模拟失败", stderr)
        self.assertIn("10%", stdout)


if __name__ == "__main__":
    unittest.main()
