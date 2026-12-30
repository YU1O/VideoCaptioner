import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.common.config import cfg
from app.core.bk_asr.faster_whisper import (
    FasterWhisperASR,
    _xxl_cuda_available,
    resolve_faster_whisper_device,
)


class FasterWhisperDeviceTests(unittest.TestCase):
    def setUp(self):
        _xxl_cuda_available.cache_clear()

    def tearDown(self):
        _xxl_cuda_available.cache_clear()

    def test_config_validator_and_ui_lists_include_auto(self):
        self.assertEqual(
            list(cfg.faster_whisper_device.validator.options),
            ["auto", "cuda", "cpu"],
        )
        widget_source = (
            Path(__file__).resolve().parents[1]
            / "app"
            / "components"
            / "FasterWhisperSettingWidget.py"
        ).read_text(encoding="utf-8")
        self.assertIn('["auto", "cuda", "cpu"]', widget_source)

    def test_xxl_cuda_available_parses_count_and_errors(self):
        ok = types.SimpleNamespace(returncode=0, stdout="CUDA device: 1\n", stderr="")
        with patch("app.core.bk_asr.faster_whisper.subprocess.run", return_value=ok):
            self.assertTrue(_xxl_cuda_available("xxl"))
        _xxl_cuda_available.cache_clear()

        zero = types.SimpleNamespace(returncode=0, stdout="CUDA device: 0\n", stderr="")
        with patch("app.core.bk_asr.faster_whisper.subprocess.run", return_value=zero):
            self.assertFalse(_xxl_cuda_available("xxl"))
        _xxl_cuda_available.cache_clear()

        failed = types.SimpleNamespace(returncode=1, stdout="", stderr="no cuda")
        with patch(
            "app.core.bk_asr.faster_whisper.subprocess.run", return_value=failed
        ):
            self.assertFalse(_xxl_cuda_available("xxl"))
        _xxl_cuda_available.cache_clear()

        with patch(
            "app.core.bk_asr.faster_whisper.subprocess.run",
            side_effect=OSError("not found"),
        ):
            self.assertFalse(_xxl_cuda_available("xxl"))
        _xxl_cuda_available.cache_clear()

        import subprocess

        with patch(
            "app.core.bk_asr.faster_whisper.subprocess.run",
            side_effect=subprocess.TimeoutExpired("xxl", 15),
        ):
            self.assertFalse(_xxl_cuda_available("xxl"))

    def test_resolve_auto_prefers_cuda_then_falls_back_to_cpu(self):
        def fake_which(name):
            return {
                "faster-whisper-xxl": "xxl.exe",
                "faster-whisper": "cpu.exe",
            }.get(name)

        with patch(
            "app.core.bk_asr.faster_whisper.shutil.which", side_effect=fake_which
        ), patch(
            "app.core.bk_asr.faster_whisper._xxl_cuda_available", return_value=True
        ):
            self.assertEqual(
                resolve_faster_whisper_device("auto"),
                ("cuda", "faster-whisper-xxl"),
            )

        with patch(
            "app.core.bk_asr.faster_whisper.shutil.which", side_effect=fake_which
        ), patch(
            "app.core.bk_asr.faster_whisper._xxl_cuda_available", return_value=False
        ):
            self.assertEqual(
                resolve_faster_whisper_device("auto"),
                ("cpu", "faster-whisper-xxl"),
            )

        def only_cpu(name):
            return "cpu.exe" if name == "faster-whisper" else None

        with patch(
            "app.core.bk_asr.faster_whisper.shutil.which", side_effect=only_cpu
        ):
            self.assertEqual(
                resolve_faster_whisper_device("auto"), ("cpu", "faster-whisper")
            )

    def test_resolve_explicit_devices_and_errors(self):
        with patch(
            "app.core.bk_asr.faster_whisper.shutil.which",
            side_effect=lambda name: "xxl.exe" if name == "faster-whisper-xxl" else None,
        ):
            self.assertEqual(
                resolve_faster_whisper_device("cuda"),
                ("cuda", "faster-whisper-xxl"),
            )
            self.assertEqual(
                resolve_faster_whisper_device("cpu"),
                ("cpu", "faster-whisper-xxl"),
            )
        with patch("app.core.bk_asr.faster_whisper.shutil.which", return_value=None):
            with self.assertRaises(OSError):
                resolve_faster_whisper_device("cuda")
            with self.assertRaises(OSError):
                resolve_faster_whisper_device("auto")
        with self.assertRaises(ValueError):
            resolve_faster_whisper_device("tpu")

    def test_asr_init_resolves_auto_and_builds_device_flag(self):
        with patch(
            "app.core.bk_asr.faster_whisper.shutil.which",
            side_effect=lambda name: "xxl.exe" if name == "faster-whisper-xxl" else None,
        ), patch(
            "app.core.bk_asr.faster_whisper._xxl_cuda_available", return_value=True
        ), patch(
            "app.core.bk_asr.faster_whisper.is_rtx_50_series", return_value=False
        ):
            asr = FasterWhisperASR(
                audio_path=b"fake-audio",
                faster_whisper_program="ignored",
                whisper_model="large-v3",
                model_dir="",
                device="auto",
            )
            self.assertEqual(asr.device, "cuda")
            self.assertEqual(asr.faster_whisper_program, "faster-whisper-xxl")
            cmd = asr._build_command("audio.wav")
            self.assertEqual(cmd[cmd.index("-d") + 1], "cuda")

        with patch(
            "app.core.bk_asr.faster_whisper.shutil.which",
            side_effect=lambda name: "xxl.exe" if name == "faster-whisper-xxl" else None,
        ), patch(
            "app.core.bk_asr.faster_whisper._xxl_cuda_available", return_value=False
        ), patch(
            "app.core.bk_asr.faster_whisper.is_rtx_50_series", return_value=False
        ):
            asr = FasterWhisperASR(
                audio_path=b"fake-audio",
                faster_whisper_program="ignored",
                whisper_model="large-v3",
                model_dir="",
                device="auto",
            )
            self.assertEqual(asr.device, "cpu")
            self.assertEqual(asr.faster_whisper_program, "faster-whisper-xxl")
            cmd = asr._build_command("audio.wav")
            self.assertEqual(cmd[cmd.index("-d") + 1], "cpu")


if __name__ == "__main__":
    unittest.main()
