# coding=utf-8
import os
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.common.local_paths import get_voice_presets_dir, resolve_qwen3_tts_home
from app.core.dubbing.voice_presets import (
    is_voice_preset_path,
    list_voice_presets,
    normalize_preset_name,
    save_voice_preset,
)
from app.core.voice_design import (
    VoiceDesignRequest,
    get_voice_design_engine,
    list_voice_design_engines,
)
from app.core.voice_design.qwen3_tts import (
    Qwen3TTSVoiceDesignEngine,
    resolve_qwen3_tts_runtime,
)


def write_wav(path: Path, seconds: float = 0.2, rate: int = 8000) -> Path:
    frames = int(seconds * rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(struct.pack("<" + "h" * frames, *([0] * frames)))
    return path


class VoicePresetsTests(unittest.TestCase):
    def test_directory_defaults_to_install_voice_presets(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VIDEO_CAPTIONER_VOICE_PRESETS_DIR", None)
            path = get_voice_presets_dir(ensure=False)
        self.assertEqual(path.name, "voice_presets")

    def test_list_and_save_presets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "voice_presets"
            source = write_wav(Path(tmp) / "new_voice.wav")
            with mock.patch.dict(
                os.environ, {"VIDEO_CAPTIONER_VOICE_PRESETS_DIR": str(root)}
            ):
                self.assertEqual(list_voice_presets(), [])
                saved = save_voice_preset(source, "温柔女声")
                self.assertEqual(saved, root / "温柔女声.wav")
                self.assertTrue(saved.is_file())
                self.assertTrue(is_voice_preset_path(saved))
                # 非音频文件与临时文件不出现在下拉里
                (root / "notes.txt").write_text("x", encoding="utf-8")
                write_wav(root / "b_voice.wav")
                names = [p.name for p in list_voice_presets()]
                self.assertEqual(names, ["b_voice.wav", "温柔女声.wav"])
                self.assertEqual(get_voice_presets_dir(), root)

    def test_save_existing_requires_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "presets"
            source = write_wav(Path(tmp) / "voice.wav")
            save_voice_preset(source, "same", directory=root)
            with self.assertRaises(FileExistsError):
                save_voice_preset(source, "same", directory=root)
            saved = save_voice_preset(source, "same", directory=root, overwrite=True)
            self.assertTrue(saved.is_file())

    def test_save_rejects_missing_and_unsupported(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                save_voice_preset(Path(tmp) / "missing.wav", "x", directory=tmp)
            bad = Path(tmp) / "bad.txt"
            bad.write_text("x", encoding="utf-8")
            with self.assertRaises(ValueError):
                save_voice_preset(bad, "x", directory=tmp)

    def test_normalize_preset_name(self):
        self.assertEqual(normalize_preset_name("  我的/音色?  ", ".wav"), "我的_音色_.wav")
        self.assertEqual(normalize_preset_name("voice.MP3", ".wav"), "voice.wav")
        self.assertEqual(normalize_preset_name("CON", ".wav"), "CON_voice.wav")
        with self.assertRaises(ValueError):
            normalize_preset_name("   ", ".wav")
        long_name = normalize_preset_name("超长音色" * 40, ".wav")
        self.assertTrue(long_name.endswith(".wav"))
        self.assertLessEqual(len(long_name), 84)


class VoiceDesignRegistryTests(unittest.TestCase):
    def test_registry_lists_qwen_engine(self):
        infos = list_voice_design_engines()
        self.assertIn("qwen3_tts_voicedesign", [info.id for info in infos])
        info = next(i for i in infos if i.id == "qwen3_tts_voicedesign")
        self.assertIn(("中文", "Chinese"), info.languages)
        engine = get_voice_design_engine(info.id)
        self.assertIs(engine, get_voice_design_engine(info.id))

    def test_qwen_engine_validates_request_before_spawn(self):
        engine = Qwen3TTSVoiceDesignEngine()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.wav"
            with self.assertRaises(ValueError):
                engine.design(VoiceDesignRequest("", "desc", "Chinese", str(out)))
            with self.assertRaises(ValueError):
                engine.design(VoiceDesignRequest("text", "", "Chinese", str(out)))

    def test_qwen_runtime_resolution_and_readiness(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "Qwen3-Audio" / "TTS"
            if os.name == "nt":
                python = home.parent / ".venv" / "Scripts" / "python.exe"
            else:
                python = home.parent / ".venv" / "bin" / "python"
            python.parent.mkdir(parents=True)
            python.write_text("", encoding="utf-8")
            model = home / "models" / "Qwen3-TTS-12Hz-1.7B-VoiceDesign"
            (model / "speech_tokenizer").mkdir(parents=True)
            (model / "model.safetensors").write_text("x", encoding="utf-8")
            (model / "speech_tokenizer" / "model.safetensors").write_text(
                "x", encoding="utf-8"
            )
            with mock.patch.dict(
                os.environ, {"QWEN3_TTS_HOME": str(home)}
            ):
                self.assertEqual(resolve_qwen3_tts_home(), home)
                project, resolved_python, resolved_model = resolve_qwen3_tts_runtime()
                self.assertEqual(project, home.resolve())
                self.assertEqual(resolved_python, python.resolve())
                self.assertEqual(resolved_model, model.resolve())
                self.assertIsNone(Qwen3TTSVoiceDesignEngine().check_ready())

            bad = Path(tmp) / "bad-home"
            bad.mkdir()
            with mock.patch.dict(os.environ, {"QWEN3_TTS_HOME": str(bad)}):
                problem = Qwen3TTSVoiceDesignEngine().check_ready()
                self.assertIsInstance(problem, str)
                self.assertIn("找不到", problem)


if __name__ == "__main__":
    unittest.main()
