import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.dubbing.audio import (
    change_tempo,
    create_timeline_audio,
    get_audio_duration_ms,
    mux_dubbed_audio,
    probe_media,
)
from app.core.dubbing.models import DubbingConfig, DubbingSegment
from app.core.dubbing.rewriter import should_rewrite
from app.core.dubbing.settings import build_dubbing_config
from app.core.dubbing.subtitle_parser import load_dubbing_segments, split_speaker
from app.core.tts import (
    EdgeTTSSynthesizer,
    IndexTTSSynthesizer,
    SpeechProviderConfig,
    SynthesisRequest,
    SynthesisResult,
    resolve_index_tts_language,
)


def write_tone(path: Path, frequency: float = 440.0, duration_ms: int = 500, amp: float = 0.25) -> Path:
    sample_rate = 24000
    count = int(sample_rate * duration_ms / 1000)
    t = np.arange(count, dtype=np.float32) / sample_rate
    data = (amp * np.sin(2 * np.pi * frequency * t) * 32767).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(data.tobytes())
    return path


class FakeSynth:
    def __init__(self, duration_ms=600):
        self.duration_ms = duration_ms
        self.calls = []

    def synthesize(self, request: SynthesisRequest) -> SynthesisResult:
        self.calls.append(request)
        path = Path(request.output_path).with_suffix(".wav")
        write_tone(path, frequency=520.0, duration_ms=self.duration_ms)
        return SynthesisResult(output_path=str(path), voice=request.voice or "fake", format="wav")


class DubbingCoreTests(unittest.TestCase):
    def test_split_speaker_formats(self):
        self.assertEqual(split_speaker("[Alice] 你好"), ("Alice", "你好"))
        self.assertEqual(split_speaker("Bob：Hello"), ("Bob", "Hello"))
        self.assertEqual(split_speaker("【小明】大家好"), ("小明", "大家好"))
        self.assertEqual(split_speaker("普通台词"), ("default", "普通台词"))

    def test_load_srt_with_speakers(self):
        with tempfile.TemporaryDirectory() as tmp:
            srt = Path(tmp) / "in.srt"
            srt.write_text(
                "1\n00:00:00,000 --> 00:00:01,200\n[Alice] 你好\n\n"
                "2\n00:00:01,300 --> 00:00:02,500\nBob: Hello\n",
                encoding="utf-8",
            )
            segments = load_dubbing_segments(str(srt), text_track="source")
            self.assertEqual(len(segments), 2)
            self.assertEqual(segments[0].speaker, "Alice")
            self.assertEqual(segments[0].text, "你好")
            self.assertEqual(segments[0].start_ms, 0)
            self.assertEqual(segments[0].end_ms, 1200)
            self.assertEqual(segments[1].speaker, "Bob")
            self.assertEqual(segments[1].text, "Hello")

    def test_should_rewrite(self):
        long_seg = DubbingSegment(1, 0, 1000, "这是一句非常非常长、一秒内肯定读不完的中文台词")
        short_seg = DubbingSegment(2, 0, 2000, "短句")
        self.assertTrue(should_rewrite(long_seg, 1.15))
        self.assertFalse(should_rewrite(short_seg, 1.15))

    def test_build_dubbing_config_from_settings(self):
        def item(value):
            return SimpleNamespace(value=value)

        cfg = SimpleNamespace(
            dubbing_provider=item("index_tts"),
            dubbing_edge_voice=item("zh-CN-YunxiNeural"),
            dubbing_index_tts_ref_audio=item("C:/voice.wav"),
            dubbing_index_tts_dir=item("C:/AI/Index-TTS"),
            dubbing_index_tts_model=item("2.5"),
            dubbing_index_tts_lang=item("ZH"),
            dubbing_fit_timing=item(False),
            dubbing_mix_original=item(True),
            dubbing_original_volume=item(30),
            dubbing_rewrite_too_long=item(True),
            llm_service=item(None),
        )
        config = build_dubbing_config(cfg)
        self.assertEqual(config.provider, "index_tts")
        self.assertEqual(config.voice, "C:/voice.wav")
        self.assertEqual(config.fit_mode, "none")
        self.assertTrue(config.mix_original_audio)
        self.assertAlmostEqual(config.original_audio_volume, 0.3)
        self.assertTrue(config.rewrite_too_long)
        self.assertEqual(config.index_tts_language, "ZH")

    def test_timeline_audio_duration_and_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = write_tone(root / "a.wav", 440, 500)
            b = write_tone(root / "b.wav", 660, 500)
            out = root / "timeline.wav"
            create_timeline_audio([(str(a), 0), (str(b), 1000)], str(out), 1800)
            self.assertTrue(out.is_file())
            duration = get_audio_duration_ms(str(out))
            self.assertGreaterEqual(duration, 1750)
            self.assertLessEqual(duration, 1850)
            # 第二段在 1 秒处，不应被归一化成静音
            with wave.open(str(out), "rb") as wf:
                samples = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2")
            self.assertGreater(int(np.max(np.abs(samples))), 100)

    def test_change_tempo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = write_tone(root / "src.wav", 440, 1000)
            out = root / "fast.wav"
            change_tempo(str(src), str(out), 2.0)
            duration = get_audio_duration_ms(str(out))
            self.assertGreaterEqual(duration, 430)
            self.assertLessEqual(duration, 570)

    def test_pipeline_audio_only_with_fake_synthesizer(self):
        from app.core.dubbing.pipeline import DubbingPipeline

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            srt = root / "in.srt"
            srt.write_text(
                "1\n00:00:00,000 --> 00:00:01,000\n第一句\n\n"
                "2\n00:00:01,000 --> 00:00:02,000\n第二句\n\n"
                "3\n00:00:02,000 --> 00:00:03,000\n第三句\n",
                encoding="utf-8",
            )
            fake = FakeSynth(duration_ms=600)
            config = DubbingConfig(
                provider="edge",
                voice="zh-CN-XiaoxiaoNeural",
                use_cache=False,
                fit_mode="tempo",
                tts_workers=2,
            )
            out = root / "out.wav"
            progress = []
            with patch(
                "app.core.dubbing.pipeline.create_speech_synthesizer",
                return_value=fake,
            ):
                result = DubbingPipeline(config).run(
                    str(srt),
                    str(out),
                    work_dir=str(root / "work"),
                    callback=lambda p, m: progress.append((p, m)),
                )
            self.assertEqual(len(result.segments), 3)
            self.assertEqual(len(fake.calls), 3)
            self.assertTrue(out.is_file())
            duration = get_audio_duration_ms(str(out))
            self.assertGreaterEqual(duration, 2900)
            self.assertLessEqual(duration, 3150)
            # 合成 0.6s，短于目标 1s：保持自然语速，不再放慢填满字幕时长
            self.assertEqual(result.segments[0].speed_factor, 1.0)
            self.assertEqual(progress[-1][0], 100)
            self.assertTrue((root / "work" / "dubbing_report.json").is_file())

    def test_timing_fit_keeps_short_and_caps_overrun_speed(self):
        from app.core.dubbing.pipeline import DubbingPipeline

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = write_tone(root / "raw.wav", 440, 1000)
            config = DubbingConfig(
                fit_mode="tempo",
                max_speed=1.4,
                target_padding_ms=80,
            )
            pipeline = object.__new__(DubbingPipeline)
            pipeline.config = config

            short = DubbingSegment(
                1, 0, 1000, "短句",
                synthesized_path=str(raw),
                synthesized_duration_ms=600,
            )
            self.assertEqual(pipeline._fit_segment(short, root), str(raw))
            self.assertEqual(short.speed_factor, 1.0)

            # 目标 920ms、原始 1000ms：约 1.087 倍，允许小幅加速
            slight = DubbingSegment(
                2, 0, 1000, "略长",
                synthesized_path=str(raw),
                synthesized_duration_ms=1000,
            )
            fitted = pipeline._fit_segment(slight, root)
            self.assertNotEqual(fitted, str(raw))
            self.assertAlmostEqual(slight.speed_factor, 1000 / 920, places=3)

            # 原始 1600ms 需要约 1.74 倍，超过上限时封顶 1.4 倍
            long_raw = write_tone(root / "long_raw.wav", 440, 1600)
            too_long = DubbingSegment(
                3, 0, 1000, "太长",
                synthesized_path=str(long_raw),
                synthesized_duration_ms=1600,
            )
            capped = pipeline._fit_segment(too_long, root)
            self.assertNotEqual(capped, str(long_raw))
            self.assertAlmostEqual(too_long.speed_factor, 1.4, places=3)
            self.assertGreaterEqual(get_audio_duration_ms(capped), 1050)

    def test_pipeline_warns_on_large_overrun_with_capped_speedup(self):
        from app.core.dubbing.pipeline import DubbingPipeline

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            srt = root / "in.srt"
            srt.write_text(
                "1\n00:00:00,000 --> 00:00:01,000\n这句太长了\n",
                encoding="utf-8",
            )
            fake = FakeSynth(duration_ms=1600)
            config = DubbingConfig(
                provider="edge",
                voice="zh-CN-XiaoxiaoNeural",
                use_cache=False,
                fit_mode="tempo",
                tts_workers=1,
            )
            with patch(
                "app.core.dubbing.pipeline.create_speech_synthesizer",
                return_value=fake,
            ):
                result = DubbingPipeline(config).run(
                    str(srt),
                    str(root / "out.wav"),
                    work_dir=str(root / "work"),
                )
            self.assertAlmostEqual(result.segments[0].speed_factor, 1.4, places=3)
            self.assertGreaterEqual(result.segments[0].fitted_duration_ms, 1050)
            self.assertTrue(any("超出目标时长" in w for w in result.warnings))

    def test_pipeline_merges_overlapping_duplicate_lines_once(self):
        from app.core.dubbing.pipeline import DubbingPipeline

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            srt = root / "in.srt"
            srt.write_text(
                "1\n00:00:00,000 --> 00:00:00,300\nありがとうございます\n\n"
                "2\n00:00:00,300 --> 00:00:01,000\nありがとうございます\n",
                encoding="utf-8",
            )
            fake = FakeSynth(duration_ms=600)
            config = DubbingConfig(
                provider="edge",
                voice="zh-CN-XiaoxiaoNeural",
                use_cache=False,
                fit_mode="tempo",
                tts_workers=1,
            )
            with patch(
                "app.core.dubbing.pipeline.create_speech_synthesizer",
                return_value=fake,
            ):
                result = DubbingPipeline(config).run(
                    str(srt),
                    str(root / "out.wav"),
                    work_dir=str(root / "work"),
                )
            # 第一句单独播放会压到第二句，合并为一次覆盖整个 0–1000ms
            self.assertEqual(len(result.segments), 1)
            self.assertGreaterEqual(len(fake.calls), 2)
            merged = result.segments[0]
            self.assertEqual(merged.end_ms, 1000)
            self.assertEqual(merged.speed_factor, 1.0)
            self.assertGreaterEqual(merged.fitted_duration_ms, 580)

    def test_pipeline_trims_overlap_with_next_line_with_fade(self):
        from app.core.dubbing.pipeline import DubbingPipeline

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            srt = root / "in.srt"
            srt.write_text(
                "1\n00:00:00,000 --> 00:00:00,500\n第一句\n\n"
                "2\n00:00:00,500 --> 00:00:02,000\n第二句\n",
                encoding="utf-8",
            )
            fake = FakeSynth(duration_ms=1000)
            config = DubbingConfig(
                provider="edge",
                voice="zh-CN-XiaoxiaoNeural",
                use_cache=False,
                fit_mode="tempo",
                tts_workers=1,
            )
            with patch(
                "app.core.dubbing.pipeline.create_speech_synthesizer",
                return_value=fake,
            ):
                result = DubbingPipeline(config).run(
                    str(srt),
                    str(root / "out.wav"),
                    work_dir=str(root / "work"),
                )
            first = result.segments[0]
            # 0.5s 字幕放不下 1s 原始音频：加速到 1.4 倍后仍超时，截断到下一句开始前
            self.assertAlmostEqual(first.speed_factor, 1.4, places=3)
            self.assertLessEqual(first.fitted_duration_ms, 520)
            self.assertTrue(any("淡出截断" in w for w in result.warnings))

    def test_mux_video_with_dubbed_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "v.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=black:s=160x90:d=2",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=330:duration=2",
                    "-shortest",
                    "-c:v",
                    "mpeg4",
                    "-c:a",
                    "aac",
                    str(video),
                ],
                check=True,
            )
            audio = root / "dub.wav"
            write_tone(audio, 660, 2000)
            out = root / "out.mp4"
            mux_dubbed_audio(str(video), str(audio), str(out), mix_original_audio=False)
            self.assertTrue(out.is_file())
            info = probe_media(str(out))
            self.assertIsNotNone(info)
            self.assertTrue(info.has_video)
            self.assertTrue(info.has_audio)


class EdgeSynthesizerTests(unittest.TestCase):
    def test_edge_synthesizer_uses_mp3_and_voice(self):
        import edge_tts

        created = {}

        class FakeCommunicate:
            def __init__(self, **kwargs):
                created.update(kwargs)

            async def save(self, path):
                Path(path).write_bytes(b"fake-mp3")

        config = SpeechProviderConfig(provider="edge", voice="zh-CN-YunxiNeural")
        synth = EdgeTTSSynthesizer(config)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "a.wav"
            with patch.object(edge_tts, "Communicate", FakeCommunicate):
                result = synth.synthesize(
                    SynthesisRequest(text="你好", output_path=str(out))
                )
        self.assertTrue(result.output_path.endswith(".mp3"))
        self.assertEqual(result.voice, "zh-CN-YunxiNeural")
        self.assertEqual(created["text"], "你好")
        self.assertEqual(created["voice"], "zh-CN-YunxiNeural")

    def test_edge_rejects_clone(self):
        synth = EdgeTTSSynthesizer(SpeechProviderConfig(provider="edge"))
        with self.assertRaises(ValueError):
            synth.synthesize(
                SynthesisRequest(
                    text="你好",
                    output_path="x.wav",
                    clone_audio_path="ref.wav",
                )
            )


class IndexTTSTests(unittest.TestCase):
    def test_language_resolution(self):
        self.assertEqual(resolve_index_tts_language("你好", "auto"), "ZH")
        self.assertEqual(resolve_index_tts_language("こんにちは", "auto"), "JA")
        self.assertEqual(resolve_index_tts_language("Hello", "auto"), "EN")
        self.assertEqual(resolve_index_tts_language("Hello", "ZH"), "ZH")

    def test_index_synthesizer_requires_reference(self):
        synth = IndexTTSSynthesizer(SpeechProviderConfig(provider="index_tts"))
        with self.assertRaises(ValueError):
            synth.synthesize(SynthesisRequest(text="你好", output_path="x.wav"))


if __name__ == "__main__":
    unittest.main()
