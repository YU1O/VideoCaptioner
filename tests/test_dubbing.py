import asyncio
import base64
import json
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
    probe_audio_duration_ms,
)
from app.core.dubbing.models import DubbingConfig, DubbingSegment
from app.core.dubbing.rewriter import should_rewrite
from app.core.dubbing.settings import (
    build_dubbing_config,
    parse_speaker_profiles,
)
from app.core.dubbing.subtitle_parser import load_dubbing_segments, split_speaker
from app.core.tts import (
    EdgeTTSSynthesizer,
    GeminiTTSSynthesizer,
    IndexTTSSynthesizer,
    SiliconFlowTTSSynthesizer,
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
        # 时间/数字开头的冒号内容不应误判为说话人
        self.assertEqual(split_speaker("12:30 出发"), ("default", "12:30 出发"))
        self.assertEqual(split_speaker("3.14: 圆周率"), ("default", "3.14: 圆周率"))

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

    def test_pipeline_run_text_keeps_whole_text_single_call(self):
        from app.core.dubbing.pipeline import DubbingPipeline

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text = "第一段文字，带标点。\n\n第二段文字；\n也不按空行拆开。"
            fake = FakeSynth(duration_ms=1500)
            config = DubbingConfig(
                provider="index_tts",
                voice="C:/voice.wav",
                use_cache=False,
                fit_mode="tempo",
                speed=1.0,
                tts_workers=1,
                mix_original_audio=True,
            )
            out = root / "reading.wav"
            progress = []
            with patch(
                "app.core.dubbing.pipeline.create_speech_synthesizer",
                return_value=fake,
            ):
                result = DubbingPipeline(config).run_text(
                    text,
                    str(out),
                    work_dir=str(root / "work"),
                    callback=lambda p, m: progress.append((p, m)),
                )
            self.assertEqual(len(fake.calls), 1)
            self.assertEqual(fake.calls[0].text, text)
            self.assertIsNone(result.video_path)
            self.assertEqual(len(result.segments), 1)
            self.assertTrue(out.is_file())
            duration = get_audio_duration_ms(str(out))
            self.assertGreaterEqual(duration, 1450)
            self.assertLessEqual(duration, 1600)
            self.assertEqual(progress[-1][0], 100)
            self.assertTrue((root / "work" / "dubbing_report.json").is_file())

    def test_pipeline_run_text_rejects_empty_and_normalizes_wav_suffix(self):
        from app.core.dubbing.pipeline import DubbingPipeline

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake = FakeSynth(duration_ms=500)
            config = DubbingConfig(provider="edge", use_cache=False, tts_workers=1)
            with patch(
                "app.core.dubbing.pipeline.create_speech_synthesizer",
                return_value=fake,
            ):
                pipeline = DubbingPipeline(config)
                with self.assertRaises(ValueError):
                    pipeline.run_text("   ", str(root / "a.wav"), work_dir=str(root / "w"))
                result = pipeline.run_text(
                    "一整段文本\n继续", str(root / "b.mp3"), work_dir=str(root / "w")
                )
            self.assertEqual(result.audio_path, root / "b.wav")
            self.assertTrue((root / "b.wav").is_file())
            self.assertFalse((root / "b.mp3").exists())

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

    def test_probe_audio_duration_without_decoding(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_tone(Path(tmp) / "tone.wav", 440, 1200)
            duration = probe_audio_duration_ms(str(path))
            self.assertGreaterEqual(duration, 1150)
            self.assertLessEqual(duration, 1250)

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


class CloudAndSpeakerTests(unittest.TestCase):
    def test_parse_speaker_profiles_nested_by_provider(self):
        raw = json.dumps(
            {
                "siliconflow": {"Alice": {"voice": "bella"}},
                "gemini": {"Bob": {"voice": "Puck"}},
            }
        )
        sf = parse_speaker_profiles(raw, "siliconflow")
        self.assertEqual(list(sf.keys()), ["Alice"])
        self.assertEqual(sf["Alice"].voice, "bella")
        gemini = parse_speaker_profiles(raw, "gemini")
        self.assertEqual(gemini["Bob"].voice, "Puck")
        self.assertEqual(parse_speaker_profiles(raw, "edge"), {})

    def test_build_config_for_cloud_providers(self):
        def item(value):
            return SimpleNamespace(value=value)

        cfg = SimpleNamespace(
            dubbing_siliconflow_api_key=item("sk-test"),
            dubbing_siliconflow_api_base=item("https://example.test/v1"),
            dubbing_siliconflow_model=item("FunAudioLLM/CosyVoice2-0.5B"),
            dubbing_siliconflow_voice=item("alex"),
            dubbing_siliconflow_ref_audio=item(""),
            dubbing_siliconflow_clone_text=item(""),
            dubbing_speed=item(1.25),
            dubbing_gain=item(2.5),
            dubbing_style_prompt=item("自然朗读"),
            dubbing_mix_original=item(True),
            dubbing_duck_original=item(True),
            dubbing_speaker_profiles=item(
                json.dumps({"siliconflow": {"Alice": {"voice": "bella"}}})
            ),
            llm_service=item(None),
        )
        config = build_dubbing_config(cfg, provider="siliconflow")
        self.assertEqual(config.provider, "siliconflow")
        self.assertEqual(config.voice, "FunAudioLLM/CosyVoice2-0.5B:alex")
        self.assertEqual(config.api_key, "sk-test")
        self.assertEqual(config.base_url, "https://example.test/v1")
        self.assertEqual(config.model, "FunAudioLLM/CosyVoice2-0.5B")
        self.assertEqual(config.speed, 1.25)
        self.assertEqual(config.gain, 2.5)
        self.assertEqual(config.style_prompt, "自然朗读")
        self.assertTrue(config.mix_original_audio)
        self.assertTrue(config.duck_original_audio)
        self.assertEqual(
            config.speaker_profiles["Alice"].voice,
            "FunAudioLLM/CosyVoice2-0.5B:bella",
        )

        gemini = build_dubbing_config(
            cfg,
            provider="gemini",
            voice="Puck",
            api_key="gem-key",
            audio_mode="replace",
            speed=1.5,
        )
        self.assertEqual(gemini.provider, "gemini")
        self.assertEqual(gemini.voice, "Puck")
        self.assertEqual(gemini.api_key, "gem-key")
        self.assertEqual(
            gemini.base_url, "https://generativelanguage.googleapis.com/v1beta"
        )
        self.assertEqual(gemini.model, "gemini-3.1-flash-tts-preview")
        self.assertFalse(gemini.mix_original_audio)
        self.assertFalse(gemini.duck_original_audio)
        self.assertEqual(gemini.speed, 1.5)

    def test_siliconflow_requires_clone_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            ref = write_tone(Path(tmp) / "ref.wav", 440, 600)

            def item(value):
                return SimpleNamespace(value=value)

            cfg = SimpleNamespace(
                dubbing_siliconflow_ref_audio=item(str(ref)),
                dubbing_siliconflow_clone_text=item(""),
                llm_service=item(None),
            )
            with self.assertRaises(ValueError):
                build_dubbing_config(cfg, provider="siliconflow", api_key="k")

    def test_siliconflow_blank_ref_clears_stale_default_clone(self):
        def item(value):
            return SimpleNamespace(value=value)

        profiles = json.dumps(
            {
                "siliconflow": {
                    "default": {
                        "clone_audio_path": "stale.wav",
                        "clone_audio_text": "旧参考",
                    }
                }
            }
        )
        cfg = SimpleNamespace(
            dubbing_siliconflow_ref_audio=item(""),
            dubbing_siliconflow_clone_text=item(""),
            dubbing_speaker_profiles=item(profiles),
            llm_service=item(None),
        )
        with self.assertRaises(ValueError):
            build_dubbing_config(
                cfg,
                provider="siliconflow",
                api_key="k",
                ref_audio="",
                clone_text="有原文没参考音频",
            )
        config = build_dubbing_config(
            cfg,
            provider="siliconflow",
            api_key="k",
            ref_audio="",
            clone_text="",
        )
        self.assertIsNone(config.speaker_profiles["default"].clone_audio_path)
        self.assertIsNone(config.speaker_profiles["default"].clone_audio_text)

    def test_pipeline_applies_per_speaker_voice_and_clone(self):
        from app.core.dubbing.models import SpeakerProfile
        from app.core.dubbing.pipeline import DubbingPipeline

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            srt = root / "in.srt"
            srt.write_text(
                "1\n00:00:00,000 --> 00:00:01,000\n[Alice] 你好\n\n"
                "2\n00:00:01,000 --> 00:00:02,000\nBob: Hello\n\n"
                "3\n00:00:02,000 --> 00:00:03,000\n普通台词\n",
                encoding="utf-8",
            )
            fake = FakeSynth(duration_ms=600)
            config = DubbingConfig(
                provider="siliconflow",
                voice="FunAudioLLM/CosyVoice2-0.5B:anna",
                use_cache=False,
                fit_mode="none",
                tts_workers=1,
                speaker_profiles={
                    "Alice": SpeakerProfile(
                        name="Alice", voice="FunAudioLLM/CosyVoice2-0.5B:bella"
                    ),
                    "Bob": SpeakerProfile(
                        name="Bob",
                        clone_audio_path="C:/fake/bob.wav",
                        clone_audio_text="我是 Bob",
                    ),
                },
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
            by_text = {call.text: call for call in fake.calls}
            self.assertEqual(
                by_text["你好"].voice, "FunAudioLLM/CosyVoice2-0.5B:bella"
            )
            self.assertIsNone(by_text["你好"].clone_audio_path)
            self.assertEqual(by_text["Hello"].clone_audio_path, "C:/fake/bob.wav")
            self.assertEqual(by_text["Hello"].clone_audio_text, "我是 Bob")
            self.assertEqual(
                by_text["普通台词"].voice, "FunAudioLLM/CosyVoice2-0.5B:anna"
            )
            self.assertEqual(len(result.segments), 3)

    def test_pipeline_applies_global_speed_for_gemini(self):
        from app.core.dubbing.pipeline import DubbingPipeline

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            srt = root / "in.srt"
            srt.write_text(
                "1\n00:00:00,000 --> 00:00:01,500\nHello\n",
                encoding="utf-8",
            )
            fake = FakeSynth(duration_ms=1000)
            config = DubbingConfig(
                provider="gemini",
                voice="Kore",
                use_cache=False,
                fit_mode="none",
                speed=2.0,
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
            seg = result.segments[0]
            self.assertGreaterEqual(seg.synthesized_duration_ms, 430)
            self.assertLessEqual(seg.synthesized_duration_ms, 570)
            self.assertGreaterEqual(seg.fitted_duration_ms, 430)
            self.assertLessEqual(seg.fitted_duration_ms, 570)


class SiliconFlowSynthesizerTests(unittest.TestCase):
    def test_cloud_synthesis_payload_and_style_prompt(self):
        import requests

        captured = {}

        class FakeResponse:
            status_code = 200
            content = b"fake-mp3-bytes"
            text = ""

        def fake_post(url, headers=None, json=None, timeout=None, **kwargs):
            captured.update(
                url=url, headers=headers, payload=json, timeout=timeout, kwargs=kwargs
            )
            return FakeResponse()

        config = SpeechProviderConfig(
            provider="siliconflow",
            voice="FunAudioLLM/CosyVoice2-0.5B:alex",
            api_key="sk-test",
            base_url="https://example.test/v1/",
            model="FunAudioLLM/CosyVoice2-0.5B",
            style_prompt="自然清晰地朗读",
            speed=1.2,
            gain=2.0,
            sample_rate=32000,
        )
        synth = SiliconFlowTTSSynthesizer(config)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "a.mp3"
            with patch.object(requests, "post", side_effect=fake_post):
                result = synth.synthesize(
                    SynthesisRequest(text="你好", output_path=str(out))
                )
            self.assertEqual(result.format, "mp3")
            self.assertEqual(Path(result.output_path).read_bytes(), b"fake-mp3-bytes")
        self.assertEqual(captured["url"], "https://example.test/v1/audio/speech")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer sk-test")
        payload = captured["payload"]
        self.assertEqual(payload["model"], "FunAudioLLM/CosyVoice2-0.5B")
        self.assertEqual(payload["voice"], "FunAudioLLM/CosyVoice2-0.5B:alex")
        self.assertEqual(payload["input"], "自然清晰地朗读<|endofprompt|>你好")
        self.assertEqual(payload["speed"], 1.2)
        self.assertEqual(payload["gain"], 2.0)
        self.assertFalse(payload["stream"])

    def test_cloud_clone_uses_uploaded_uri(self):
        import requests

        captured = {}

        class FakeResponse:
            status_code = 200
            content = b"fake-mp3-bytes"
            text = ""

        def fake_post(url, headers=None, json=None, timeout=None, **kwargs):
            captured["payload"] = json
            return FakeResponse()

        config = SpeechProviderConfig(
            provider="siliconflow",
            voice="FunAudioLLM/CosyVoice2-0.5B:anna",
            api_key="sk-test",
            base_url="https://example.test/v1",
            model="FunAudioLLM/CosyVoice2-0.5B",
        )
        synth = SiliconFlowTTSSynthesizer(config)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "a.mp3"
            with patch(
                "app.core.tts.siliconflow.VoiceCloneManager.upload_voice",
                return_value="speech:demo:abc",
            ) as upload, patch.object(requests, "post", side_effect=fake_post):
                synth.synthesize(
                    SynthesisRequest(
                        text="你好",
                        output_path=str(out),
                        clone_audio_path="C:/ref.wav",
                        clone_audio_text="参考原文",
                    )
                )
        upload.assert_called_once_with(
            audio_path="C:/ref.wav",
            text="参考原文",
            model="FunAudioLLM/CosyVoice2-0.5B",
        )
        self.assertEqual(captured["payload"]["voice"], "speech:demo:abc")


class GeminiSynthesizerTests(unittest.TestCase):
    def test_gemini_wraps_pcm_and_applies_voice_and_style(self):
        import requests

        sample_rate = 24000
        samples = (
            (0.3 * np.sin(2 * np.pi * 440 * np.arange(sample_rate // 2) / sample_rate))
            * 32767
        ).astype("<i2")
        response_body = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "inlineData": {
                                    "mimeType": "audio/L16;rate=24000",
                                    "data": base64.b64encode(samples.tobytes()).decode(),
                                }
                            }
                        ]
                    }
                }
            ]
        }

        class FakeResponse:
            status_code = 200
            text = ""

            def json(self):
                return response_body

        captured = {}

        def fake_post(url, headers=None, json=None, timeout=None, **kwargs):
            captured.update(url=url, headers=headers, payload=json)
            return FakeResponse()

        config = SpeechProviderConfig(
            provider="gemini",
            voice="Kore",
            api_key="gem-key",
            base_url="https://generativelanguage.googleapis.com/v1beta",
            model="gemini-3.1-flash-tts-preview",
        )
        synth = GeminiTTSSynthesizer(config)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "a.mp3"
            with patch.object(requests, "post", side_effect=fake_post):
                result = synth.synthesize(
                    SynthesisRequest(
                        text="Hello",
                        output_path=str(out),
                        style_prompt="Read cheerfully",
                    )
                )
            self.assertEqual(result.format, "wav")
            self.assertTrue(result.output_path.endswith(".wav"))
            with wave.open(result.output_path, "rb") as wf:
                self.assertEqual(wf.getframerate(), 24000)
                self.assertEqual(wf.getnchannels(), 1)
                self.assertEqual(wf.getnframes(), len(samples))
        self.assertIn(
            "/models/gemini-3.1-flash-tts-preview:generateContent", captured["url"]
        )
        self.assertEqual(captured["headers"]["x-goog-api-key"], "gem-key")
        speech_config = captured["payload"]["generationConfig"]["speechConfig"]
        self.assertEqual(
            speech_config["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"], "Kore"
        )
        prompt_text = captured["payload"]["contents"][0]["parts"][0]["text"]
        self.assertIn("Read cheerfully", prompt_text)
        self.assertIn("Hello", prompt_text)

    def test_gemini_rejects_clone(self):
        synth = GeminiTTSSynthesizer(
            SpeechProviderConfig(provider="gemini", api_key="gem-key")
        )
        with self.assertRaises(ValueError):
            synth.synthesize(
                SynthesisRequest(
                    text="Hello",
                    output_path="x.wav",
                    clone_audio_path="ref.wav",
                    clone_audio_text="ref",
                )
            )


class OpenAITTSCompatibleTests(unittest.TestCase):
    def test_openai_synthesizer_posts_speech_payload_and_writes_audio(self):
        import requests
        from app.core.tts import OpenAITTSSynthesizer

        class FakeResponse:
            status_code = 200
            headers = {"Content-Type": "audio/mpeg"}
            content = b"ID3fake-mp3-audio"

        captured = {}

        def fake_post(url, headers=None, json=None, timeout=None, **kwargs):
            captured.update(url=url, headers=headers, payload=json, timeout=timeout)
            return FakeResponse()

        config = SpeechProviderConfig(
            provider="openai",
            voice="nova",
            api_key="sk-test",
            base_url="http://localhost:8000/v1/",
            model="tts-1",
            response_format="mp3",
            speed=1.2,
            timeout=30,
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "speech.wav"
            with patch.object(requests, "post", side_effect=fake_post):
                result = OpenAITTSSynthesizer(config).synthesize(
                    SynthesisRequest(text="你好，兼容接口", output_path=str(out))
                )
            self.assertEqual(result.output_path, str(Path(tmp) / "speech.mp3"))
            self.assertEqual(result.voice, "nova")
            self.assertEqual(result.format, "mp3")
            self.assertEqual(Path(result.output_path).read_bytes(), b"ID3fake-mp3-audio")

        self.assertEqual(captured["url"], "http://localhost:8000/v1/audio/speech")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer sk-test")
        self.assertEqual(captured["payload"]["model"], "tts-1")
        self.assertEqual(captured["payload"]["input"], "你好，兼容接口")
        self.assertEqual(captured["payload"]["voice"], "nova")
        self.assertEqual(captured["payload"]["response_format"], "mp3")
        self.assertAlmostEqual(captured["payload"]["speed"], 1.2)
        self.assertEqual(captured["timeout"], 30)

    def test_openai_full_endpoint_custom_voice_and_optional_key(self):
        import requests
        from app.core.tts import OpenAITTSSynthesizer

        class FakeResponse:
            status_code = 200
            headers = {"Content-Type": "audio/mpeg"}
            content = b"ID3audio"

        captured = {}

        def fake_post(url, headers=None, json=None, timeout=None, **kwargs):
            captured.update(url=url, headers=headers, payload=json)
            return FakeResponse()

        config = SpeechProviderConfig(
            provider="openai",
            voice="alloy",
            api_key="",
            base_url="http://127.0.0.1:9000/custom/audio/speech",
            model="",
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "speech.mp3"
            with patch.object(requests, "post", side_effect=fake_post):
                result = OpenAITTSSynthesizer(config).synthesize(
                    SynthesisRequest(
                        text="Hello", output_path=str(out), voice="my-custom-voice"
                    )
                )
        self.assertEqual(captured["url"], "http://127.0.0.1:9000/custom/audio/speech")
        self.assertNotIn("Authorization", captured["headers"])
        self.assertEqual(captured["payload"]["model"], "tts-1")
        self.assertEqual(captured["payload"]["voice"], "my-custom-voice")
        self.assertEqual(result.voice, "my-custom-voice")

    def test_openai_rejects_clone_and_reports_api_errors(self):
        import requests
        from app.core.tts import OpenAITTSSynthesizer

        class ErrorResponse:
            status_code = 401
            headers = {"Content-Type": "application/json"}
            content = b'{"error":{"message":"bad key"}}'
            text = content.decode("utf-8")

        synth = OpenAITTSSynthesizer(
            SpeechProviderConfig(provider="openai", api_key="bad")
        )
        with self.assertRaises(ValueError):
            synth.synthesize(
                SynthesisRequest(
                    text="Hello",
                    output_path="x.mp3",
                    clone_audio_path="ref.wav",
                )
            )
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "x.mp3"
            with patch.object(requests, "post", return_value=ErrorResponse()):
                with self.assertRaises(ValueError) as ctx:
                    synth.synthesize(SynthesisRequest(text="Hello", output_path=str(out)))
            self.assertIn("API Key", str(ctx.exception))
            self.assertIn("bad key", str(ctx.exception))

    def test_openai_config_defaults_env_and_aliases(self):
        from app.core.dubbing.settings import (
            build_dubbing_config,
            normalize_dubbing_provider,
        )

        def item(value):
            return SimpleNamespace(value=value)

        cfg = SimpleNamespace(
            dubbing_provider=item("openai"),
            dubbing_openai_api_key=item(""),
            dubbing_openai_api_base=item(""),
            dubbing_openai_model=item(""),
            dubbing_openai_voice=item(""),
        )
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-env"}, clear=False):
            config = build_dubbing_config(cfg)
        self.assertEqual(config.provider, "openai")
        self.assertEqual(config.api_key, "sk-env")
        self.assertEqual(config.base_url, "https://api.openai.com/v1")
        self.assertEqual(config.model, "tts-1")
        self.assertEqual(config.voice, "alloy")

        override = build_dubbing_config(
            cfg,
            provider="openai-compatible",
            api_key="sk-explicit",
            api_base="http://localhost:9000/v1",
            model="custom-model",
            voice="custom-voice",
        )
        self.assertEqual(override.provider, "openai")
        self.assertEqual(override.api_key, "sk-explicit")
        self.assertEqual(override.base_url, "http://localhost:9000/v1")
        self.assertEqual(override.model, "custom-model")
        self.assertEqual(override.voice, "custom-voice")
        self.assertEqual(normalize_dubbing_provider("openai_tts"), "openai")
        self.assertEqual(normalize_dubbing_provider("compatible"), "openai")

    def test_openai_factory_label_and_cli_choice(self):
        from app.cli.main import build_parser
        from app.core.tts import (
            TTS_PROVIDER_LABELS,
            OpenAITTSSynthesizer,
            create_speech_synthesizer,
        )

        self.assertEqual(TTS_PROVIDER_LABELS["openai"], "OpenAI 兼容 TTS")
        synth = create_speech_synthesizer(
            SpeechProviderConfig(provider="openai", voice="nova")
        )
        self.assertIsInstance(synth, OpenAITTSSynthesizer)
        args = build_parser().parse_args(
            ["dub", "sub.srt", "--provider", "openai", "--api-base", "http://localhost:9000/v1"]
        )
        self.assertEqual(args.provider, "openai")
        self.assertEqual(args.api_base, "http://localhost:9000/v1")


class CliDubbingOptionsTests(unittest.TestCase):
    def test_dub_parser_accepts_cloud_and_speaker_options(self):
        from app.cli.main import _build_speaker_profiles, build_parser
        from app.core.dubbing import SpeakerProfile

        parser = build_parser()
        args = parser.parse_args(
            [
                "dub",
                "sub.srt",
                "--provider",
                "siliconflow",
                "--api-key",
                "sk-test",
                "--audio-mode",
                "duck",
                "--speed",
                "1.2",
                "--gain",
                "2.5",
                "--style-prompt",
                "自然朗读",
                "--speaker-voice",
                "Alice=bella",
                "--speaker-clone",
                "Bob=ref.wav|我是 Bob",
            ]
        )
        self.assertEqual(args.provider, "siliconflow")
        self.assertEqual(args.audio_mode, "duck")
        self.assertEqual(args.speed, 1.2)
        self.assertEqual(args.gain, 2.5)
        profiles = _build_speaker_profiles(args, SpeakerProfile)
        self.assertEqual(profiles["Alice"].voice, "bella")
        self.assertEqual(profiles["Bob"].clone_audio_path, "ref.wav")
        self.assertEqual(profiles["Bob"].clone_audio_text, "我是 Bob")


if __name__ == "__main__":
    unittest.main()
