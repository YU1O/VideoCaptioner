import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.bk_asr.asr_data import ASRData, ASRDataSeg
from app.core.entities import SubtitleLayoutEnum
from app.core.subtitle import ass_renderer
from app.core.subtitle.ass_renderer import (
    ASS_FILTER_ERROR,
    _default_background,
    _ensure_ass_filter_supported,
    _filter_path,
    _run_ffmpeg_with_progress,
    ffmpeg_supports_ass_filter,
    render_ass_video,
)
from app.core.subtitle.ass_utils import parse_ass_info


class _FakeStderr:
    def __init__(self, lines):
        self._lines = list(lines)

    def readline(self):
        return self._lines.pop(0) if self._lines else ""


class _FakeProcess:
    def __init__(self, lines, return_code=0):
        self.stderr = _FakeStderr(lines)
        self.return_code = return_code
        self.killed = False
        self.waited = False

    def wait(self):
        self.waited = True
        return self.return_code

    def poll(self):
        if self.killed:
            return -9
        return self.return_code if self.waited else None

    def kill(self):
        self.killed = True


class AssFilterPrecheckTest(unittest.TestCase):
    def test_detects_ass_filter_from_ffmpeg_filters(self):
        result = SimpleNamespace(
            returncode=0, stdout=" ... ass               V->V       Render ASS subtitles\n"
        )
        with patch.object(ass_renderer.subprocess, "run", return_value=result):
            self.assertTrue(ffmpeg_supports_ass_filter())

    def test_missing_filter_or_ffmpeg_returns_false(self):
        with patch.object(
            ass_renderer.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=0, stdout=" ... subtitles  V->V\n"),
        ):
            self.assertFalse(ffmpeg_supports_ass_filter())
        with patch.object(
            ass_renderer.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=1, stdout=""),
        ):
            self.assertFalse(ffmpeg_supports_ass_filter())
        with patch.object(
            ass_renderer.subprocess, "run", side_effect=OSError("ffmpeg not found")
        ):
            self.assertFalse(ffmpeg_supports_ass_filter())

    def test_ensure_raises_friendly_error(self):
        with patch.object(ass_renderer, "ffmpeg_supports_ass_filter", return_value=False):
            with self.assertRaises(RuntimeError) as ctx:
                _ensure_ass_filter_supported()
        self.assertEqual(str(ctx.exception), ASS_FILTER_ERROR)

    def test_render_ass_video_fails_before_touching_files_when_filter_missing(self):
        data = ASRData([ASRDataSeg("hello", 0, 1000)])
        with (
            patch.object(ass_renderer, "ffmpeg_supports_ass_filter", return_value=False),
            patch.object(ass_renderer, "_get_video_resolution") as get_res,
        ):
            with self.assertRaises(RuntimeError) as ctx:
                render_ass_video(
                    "in.mp4",
                    data,
                    "out.mp4",
                    "Style: Default,Arial,40",
                    SubtitleLayoutEnum.ONLY_ORIGINAL,
                )
        self.assertEqual(str(ctx.exception), ASS_FILTER_ERROR)
        get_res.assert_not_called()


class AssHelperTest(unittest.TestCase):
    def test_default_background_is_generated_with_pil(self):
        with tempfile.TemporaryDirectory() as tmp:
            resource_root = Path(tmp) / "resource"
            with patch.object(ass_renderer, "RESOURCE_PATH", resource_root):
                with patch.object(
                    ass_renderer.subprocess, "run", side_effect=AssertionError("no ffmpeg")
                ):
                    path = _default_background(320, 180)
            self.assertEqual(path, resource_root / "assets" / "default_bg.png")
            self.assertTrue(path.exists())
            with Image.open(path) as img:
                self.assertEqual(img.size, (320, 180))
                self.assertEqual(img.convert("RGB").getpixel((0, 0)), (0, 0, 0))
            # 已存在的默认背景尺寸不匹配时重新生成
            with patch.object(ass_renderer, "RESOURCE_PATH", resource_root):
                path2 = _default_background(640, 360)
            self.assertEqual(path2, path)
            with Image.open(path) as img:
                self.assertEqual(img.size, (640, 360))

    def test_filter_path_uses_forward_slashes_and_escapes_drive_colon(self):
        path = r"C:\Users\me\sub dir\a.ass" if os.name == "nt" else "C:/Users/me/a.ass"
        escaped = _filter_path(path)
        expected = r"C\:/Users/me/sub dir/a.ass" if os.name == "nt" else r"C\:/Users/me/a.ass"
        self.assertEqual(escaped, expected)

    def test_progress_helper_reports_percentage_and_finish(self):
        process = _FakeProcess(
            [
                "Duration: 00:00:10.00, start: 0.000000\n",
                "frame=  1 time=00:00:02.50 bitrate=1kbps\n",
                "frame=  2 time=00:00:05.00 bitrate=1kbps\n",
            ],
            return_code=0,
        )
        progress = []
        with patch.object(
            ass_renderer.subprocess, "Popen", return_value=process
        ) as popen:
            _run_ffmpeg_with_progress(
                ["ffmpeg", "-i", "in.mp4", "out.mp4"],
                lambda pct, msg: progress.append((pct, msg)),
            )
        self.assertEqual(
            progress,
            [("25", "正在合成"), ("50", "正在合成"), ("100", "合成完成")],
        )
        self.assertEqual(
            popen.call_args.kwargs["creationflags"],
            getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0)
            if os.name == "nt"
            else 0,
        )

    def test_progress_helper_error_contains_stderr_tail(self):
        process = _FakeProcess(["x" * 3000 + "\n", "REAL FFMPEG ERROR\n"], return_code=1)
        with patch.object(ass_renderer.subprocess, "Popen", return_value=process):
            with self.assertRaises(RuntimeError) as ctx:
                _run_ffmpeg_with_progress(
                    ["ffmpeg", "-i", "in.mp4", "out.mp4"], None
                )
        self.assertIn("返回码 1", str(ctx.exception))
        self.assertIn("REAL FFMPEG ERROR", str(ctx.exception))

    def test_progress_helper_kills_process_when_callback_raises(self):
        process = _FakeProcess(["Duration: 00:00:10.00\n", "time=00:00:05.00\n"])
        with patch.object(ass_renderer.subprocess, "Popen", return_value=process):
            with self.assertRaises(RuntimeError) as ctx:
                _run_ffmpeg_with_progress(
                    ["ffmpeg", "out.mp4"],
                    lambda pct, msg: (_ for _ in ()).throw(RuntimeError("stop")),
                )
        self.assertEqual(str(ctx.exception), "stop")
        self.assertTrue(process.killed)


class AssUtilsParseTest(unittest.TestCase):
    def test_parse_uses_format_order_and_accepts_float_integer_fields(self):
        content = """[Script Info]
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, MarginL, MarginR, Spacing, MarginV
Style: Default,Noto Sans SC,48.0,54.0,56.0,1.5,20

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
        info = parse_ass_info(content)
        self.assertEqual((info.video_width, info.video_height), (1080, 1920))
        style = info.get_style("Default")
        self.assertEqual(style.font_name, "Noto Sans SC")
        self.assertEqual(style.font_size, 48)
        self.assertEqual((style.margin_l, style.margin_r), (54, 56))
        self.assertEqual(style.spacing, 1.5)

    def test_parse_works_when_styles_section_is_last_and_falls_back(self):
        content = """[V4+ Styles]
Format: Name, Fontname, Fontsize, MarginL, MarginR, Spacing
Style: Default,Arial,40.5,10,12,0.5"""
        info = parse_ass_info(content)
        self.assertIn("Default", info.styles)
        self.assertEqual(info.get_style("Default").font_size, 40)
        self.assertEqual(info.get_style("Default").margin_r, 12)

        empty = parse_ass_info("[Script Info]\nPlayResX: 640\n")
        self.assertEqual((empty.video_width, empty.video_height), (640, 720))
        fallback = empty.get_style("Anything")
        self.assertEqual((fallback.name, fallback.font_name, fallback.font_size), ("Default", "Arial", 40))


if __name__ == "__main__":
    unittest.main()
