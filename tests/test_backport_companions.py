import inspect
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.bk_asr.asr_data import ASRDataSeg
from app.core.bk_asr.faster_whisper import FasterWhisperASR
from app.core.bk_asr.whisper_api import WhisperAPI
from app.core.subtitle_processor.optimize import SubtitleOptimizer
from app.core.subtitle_processor.prompt import (
    OPTIMIZER_PROMPT,
    SPLIT_PROMPT_SENTENCE,
)
from app.core.subtitle_processor.split import preprocess_segments
from app.core.utils.platform_utils import get_available_transcribe_models
from app.core.utils.text_utils import count_words, is_space_separated_language
from app.core.utils.video_utils import temporary_subtitle_file


class PromptAndAgentParamTest(unittest.TestCase):
    def test_latest_prompts_port(self):
        self.assertIn("<instructions>", SPLIT_PROMPT_SENTENCE)
        self.assertIn("倒计时", SPLIT_PROMPT_SENTENCE)
        self.assertIn("${max_word_count_cjk}", SPLIT_PROMPT_SENTENCE)
        self.assertIn("<input_format>", OPTIMIZER_PROMPT)
        self.assertIn("<reference>", OPTIMIZER_PROMPT)

    def test_optimizer_uses_reference_tag_and_low_temperature(self):
        signature = inspect.signature(SubtitleOptimizer.__init__)
        self.assertEqual(signature.parameters["temperature"].default, 0.2)
        optimizer = object.__new__(SubtitleOptimizer)
        optimizer.custom_prompt = "test context"
        prompt = optimizer._build_user_prompt({"1": "hello"})
        self.assertIn("<reference>test context</reference>", prompt)
        self.assertNotIn("<prompt>", prompt)


class TextUtilsTest(unittest.TestCase):
    def test_space_separated_languages_and_word_count(self):
        self.assertTrue(is_space_separated_language("привет"))
        self.assertTrue(is_space_separated_language("hello"))
        self.assertTrue(is_space_separated_language("GPT-4"))
        self.assertTrue(is_space_separated_language("20-50"))
        self.assertFalse(is_space_separated_language("你好"))
        self.assertEqual(count_words("привет мир"), 2)
        self.assertEqual(count_words("hello world"), 2)
        self.assertEqual(count_words("你好世界"), 4)
        self.assertEqual(count_words("GPT-4 well-known 20-50"), 3)

    def test_split_to_word_segments_keeps_hyphenated_tokens(self):
        from app.core.bk_asr.asr_data import ASRData

        data = ASRData(
            [ASRDataSeg("GPT-4 supports 20-50 well-known modes", 0, 4000)]
        )
        data.split_to_word_segments()
        texts = [seg.text for seg in data.segments]
        self.assertIn("GPT-4", texts)
        self.assertIn("20-50", texts)
        self.assertIn("well-known", texts)

    def test_preprocess_segments_adds_space_only_for_space_languages(self):
        segments = [
            ASRDataSeg("你好", 0, 1000),
            ASRDataSeg("привет", 1000, 2000),
            ASRDataSeg("hello", 2000, 3000),
        ]
        result = preprocess_segments(segments, need_lower=False)
        self.assertEqual([seg.text for seg in result], ["你好", "привет ", "hello "])


class FasterWhisperCommandTest(unittest.TestCase):
    def test_uses_initial_prompt_flag(self):
        asr = object.__new__(FasterWhisperASR)
        asr.faster_whisper_program = "faster-whisper-xxl"
        asr.model_path = "base"
        asr.model_dir = ""
        asr.device = "cpu"
        asr.output_format = "srt"
        asr.language = ""
        asr.output_dir = ""
        asr.vad_filter = False
        asr.vad_method = None
        asr.ff_mdx_kim2 = False
        asr.one_word = 0
        asr.sentence = False
        asr.prompt = "测试提示词"
        with patch(
            "app.core.bk_asr.faster_whisper.is_rtx_50_series", return_value=False
        ):
            cmd = asr._build_command("audio.wav")
        self.assertIn("--initial_prompt", cmd)
        self.assertNotIn("--prompt", cmd)


class WhisperApiTypeGuardTest(unittest.TestCase):
    def test_string_response_raises_clear_error(self):
        api = object.__new__(WhisperAPI)
        api.language = "en"
        api.prompt = ""
        api.need_word_time_stamp = False
        api.base_url = "https://example.com/v1"
        api.model = "whisper-1"
        api.file_binary = b"audio"
        api.client = SimpleNamespace(
            audio=SimpleNamespace(
                transcriptions=SimpleNamespace(create=lambda **kwargs: "not-a-dict")
            )
        )
        with self.assertRaisesRegex(ValueError, "returned type error"):
            api._submit()

    def test_top_level_text_without_segments_becomes_single_segment(self):
        api = object.__new__(WhisperAPI)
        api.need_word_time_stamp = False
        segments = api._make_segments({"text": "你好世界", "duration": 2.5})
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0].text, "你好世界")
        self.assertEqual((segments[0].start_time, segments[0].end_time), (0, 2500))

        empty_duration = api._make_segments({"text": "fallback"})
        self.assertEqual(empty_duration[0].end_time, 3000)

    def test_word_timestamps_used_when_requested(self):
        api = object.__new__(WhisperAPI)
        api.need_word_time_stamp = True
        segments = api._make_segments(
            {
                "words": [{"word": "hi", "start": 0.1, "end": 0.4}],
                "segments": [{"text": "hi there", "start": 0, "end": 1}],
            }
        )
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0].text, "hi")

    def test_wav_upload_uses_wav_filename_and_mime(self):
        captured = {}
        api = object.__new__(WhisperAPI)
        api.language = "en"
        api.prompt = ""
        api.need_word_time_stamp = False
        api.base_url = "https://example.com/v1"
        api.model = "whisper-1"
        api.file_binary = b"RIFF\x00\x00\x00\x00WAVEfmt "
        api.client = SimpleNamespace(
            audio=SimpleNamespace(
                transcriptions=SimpleNamespace(
                    create=lambda **kwargs: (
                        captured.update(kwargs)
                        or SimpleNamespace(to_dict=lambda: {"segments": []})
                    )
                )
            )
        )
        api._submit()
        self.assertEqual(captured["file"][0], "audio.wav")
        self.assertEqual(captured["file"][2], "audio/wav")


class TemporarySubtitleFileTest(unittest.TestCase):
    def test_unique_temp_file_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            subtitle = Path(tmp) / "test.srt"
            subtitle.write_text("1\n00:00:00,000 --> 00:00:01,000\nhello\n", encoding="utf-8")
            with temporary_subtitle_file(str(subtitle)) as first:
                self.assertTrue(Path(first).is_file())
                self.assertEqual(Path(first).suffix, ".srt")
                with temporary_subtitle_file(str(subtitle)) as second:
                    self.assertNotEqual(first, second)
                    self.assertTrue(Path(second).is_file())
                self.assertFalse(Path(second).exists())
            self.assertFalse(Path(first).exists())


class SoftSubtitleAndPlatformUtilsTest(unittest.TestCase):
    def test_soft_subtitle_failure_raises(self):
        from app.core.utils import video_utils

        with tempfile.TemporaryDirectory() as tmp:
            input_file = str(Path(tmp) / "input.mp4")
            subtitle_file = str(Path(tmp) / "subtitle.srt")
            output_file = str(Path(tmp) / "output.mp4")
            error = subprocess.CalledProcessError(
                1, ["ffmpeg"], output="", stderr="ffmpeg failed"
            )
            with patch.object(
                video_utils.subprocess, "run", side_effect=error
            ) as run_mock:
                with self.assertRaises(subprocess.CalledProcessError):
                    video_utils._add_subtitles_with_temp_subtitle(
                        input_file,
                        subtitle_file,
                        output_file,
                        soft_subtitle=True,
                    )
            self.assertTrue(run_mock.call_args.kwargs.get("check"))

    def test_reveal_in_explorer_windows_uses_select(self):
        import app.core.utils.platform_utils as pu

        with patch.object(pu.platform, "system", return_value="Windows"), patch.object(
            pu.os, "startfile", create=True
        ), patch.object(pu.subprocess, "Popen") as popen:
            pu.reveal_in_explorer(r"C:\tmp\subtitle.srt")
            args = popen.call_args.args[0]
            self.assertEqual(args[0], "explorer")
            self.assertIn("/select,", args)
            self.assertTrue(args[-1].endswith("subtitle.srt"))

    def test_get_subprocess_kwargs(self):
        import app.core.utils.platform_utils as pu

        with patch.object(pu.platform, "system", return_value="Linux"):
            self.assertEqual(pu.get_subprocess_kwargs(), {})
        with patch.object(pu.platform, "system", return_value="Windows"):
            kwargs = pu.get_subprocess_kwargs()
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                self.assertEqual(
                    kwargs.get("creationflags"), subprocess.CREATE_NO_WINDOW
                )


class LocalModelCapabilityTest(unittest.TestCase):
    def test_local_models_have_explicit_language_capabilities(self):
        from app.core.entities import (
            ASR_LANGUAGE_CAPABILITIES,
            TranscribeLanguageEnum,
            TranscribeModelEnum,
        )

        for model in (TranscribeModelEnum.QWEN3_ASR, TranscribeModelEnum.MOSS_ASR):
            capability = ASR_LANGUAGE_CAPABILITIES[model]
            self.assertTrue(capability.supports_auto)
            self.assertIn(
                TranscribeLanguageEnum.CHINESE, capability.supported_languages
            )
            self.assertNotIn(
                TranscribeLanguageEnum.AUTO, capability.supported_languages
            )


class PlatformModelFilterTest(unittest.TestCase):
    def test_macos_filters_faster_whisper(self):
        from app.core.entities import TranscribeModelEnum
        import app.core.utils.platform_utils as pu

        with patch.object(pu.platform, "system", return_value="Darwin"):
            models = get_available_transcribe_models()
            self.assertNotIn(TranscribeModelEnum.FASTER_WHISPER, models)
        with patch.object(pu.platform, "system", return_value="Windows"):
            models = get_available_transcribe_models()
            self.assertIn(TranscribeModelEnum.FASTER_WHISPER, models)


if __name__ == "__main__":
    unittest.main()