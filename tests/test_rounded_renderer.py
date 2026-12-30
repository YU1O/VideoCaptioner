import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.bk_asr.asr_data import ASRData, ASRDataSeg
from app.core.entities import SubtitleLayoutEnum
from app.core.subtitle.rounded_renderer import (
    _build_subtitle_timeline,
    _escape_ffconcat_path,
    _run_ffmpeg_overlay,
    render_rounded_video,
)


def _draw_band(width: int, height: int, y0: int, y1: int) -> Image.Image:
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, y0, 240, y1], fill=(255, 0, 0, 255))
    return img


def _manifest_entries(manifest_text: str) -> list[tuple[str, float]]:
    entries = []
    current = None
    for line in manifest_text.splitlines():
        if line.startswith("file '"):
            current = line[len("file '") : -1]
        elif line.startswith("duration ") and current is not None:
            entries.append((current, float(line.split()[1])))
            current = None
    return entries


class SubtitleTimelineTest(unittest.TestCase):
    def test_timeline_slices_gaps_and_overlaps(self):
        timeline = _build_subtitle_timeline(
            [(1.0, 3.0, 0), (2.0, 4.0, 1), (6.0, 7.0, 2)], 8.0
        )
        self.assertEqual(
            timeline,
            [
                (0.0, 1.0, ()),
                (1.0, 2.0, (0,)),
                (2.0, 3.0, (0, 1)),
                (3.0, 4.0, (1,)),
                (4.0, 6.0, ()),
                (6.0, 7.0, (2,)),
                (7.0, 8.0, ()),
            ],
        )

    def test_timeline_clamps_to_duration_and_drops_empty_ranges(self):
        timeline = _build_subtitle_timeline(
            [(-1.0, 1.0, 0), (7.0, 10.0, 1), (3.0, 3.0, 2)], 8.0
        )
        self.assertEqual(
            timeline,
            [(0.0, 1.0, (0,)), (1.0, 7.0, ()), (7.0, 8.0, (1,))],
        )
        self.assertEqual(_build_subtitle_timeline([(0.0, 1.0, 0)], 0.0), [])

    def test_ffconcat_path_escapes_single_quotes(self):
        escaped = _escape_ffconcat_path(Path("C:/tmp/it's/sub.png"))
        self.assertEqual(escaped, "C:/tmp/it'\\''s/sub.png")


class RoundedRendererSinglePassTest(unittest.TestCase):
    def _run_and_capture(self, segments, duration):
        data = ASRData(segments)
        captured = {}
        saved_names = []
        original_save = Image.Image.save

        def tracking_save(self_img, fp, format=None, **params):
            if isinstance(fp, (str, Path)):
                saved_names.append(Path(fp).name)
            return original_save(self_img, fp, format=format, **params)

        def fake_render(primary, secondary, width, height, style):
            return _draw_band(width, height, height - 80, height - 21)

        def fake_overlay(cmd, video_duration, progress_callback):
            manifest_path = Path(
                next(arg for arg in cmd if str(arg).endswith(".ffconcat"))
            )
            temp_path = manifest_path.parent
            manifest_text = manifest_path.read_text(encoding="utf-8")
            entries = _manifest_entries(manifest_text)
            files = {}
            for rel_path, _ in entries:
                path = Path(rel_path.replace("'\\''", "'"))
                with Image.open(path) as img:
                    files[path.name] = img.size
            captured.update(
                {
                    "cmd": cmd,
                    "manifest": manifest_text,
                    "entries": entries,
                    "files": files,
                    "existing_files": sorted(p.name for p in temp_path.iterdir()),
                    "full_pngs": list(temp_path.glob("full_*.png")),
                    "saved_names": list(saved_names),
                }
            )
            Path(cmd[-1]).write_bytes(b"video")
            if progress_callback:
                progress_callback(100, "合成完成")

        with tempfile.TemporaryDirectory() as tmp:
            output_path = Path(tmp) / "out.mp4"
            progress = []
            with (
                patch(
                    "app.core.subtitle.rounded_renderer._get_video_info",
                    return_value=(1280, 720, duration),
                ),
                patch(
                    "app.core.subtitle.rounded_renderer.render_subtitle_image",
                    side_effect=fake_render,
                ),
                patch.object(Image.Image, "save", tracking_save),
                patch(
                    "app.core.subtitle.rounded_renderer._run_ffmpeg_overlay",
                    side_effect=fake_overlay,
                ),
            ):
                render_rounded_video(
                    "input.mp4",
                    data,
                    str(output_path),
                    rounded_style={},
                    layout=SubtitleLayoutEnum.ONLY_ORIGINAL,
                    progress_callback=lambda pct, msg: progress.append((pct, msg)),
                )
            self.assertTrue(output_path.exists())
        return captured, progress

    def test_many_segments_use_one_concat_overlay_and_crop_to_band(self):
        segments = [
            ASRDataSeg(f"line {i}", i * 1000, i * 1000 + 900) for i in range(151)
        ]
        captured, progress = self._run_and_capture(segments, 200.0)

        cmd = captured["cmd"]
        self.assertEqual(cmd.count("ffmpeg"), 1)
        self.assertIn("-f", cmd)
        self.assertIn("concat", cmd)
        filter_idx = cmd.index("-filter_complex")
        self.assertEqual(
            cmd[filter_idx + 1],
            "[0:v][1:v]overlay=0:640:eof_action=pass:shortest=0[v]",
        )
        self.assertIn("-t", cmd)
        self.assertEqual(cmd[cmd.index("-t") + 1], "200.000000")
        self.assertIn("+faststart", cmd)

        # 每条字幕直接生成共同垂直带 [640, 700) 的裁剪图，全程不写全帧 PNG
        self.assertEqual(captured["full_pngs"], [])
        self.assertFalse(
            any(name.startswith("full_") for name in captured["saved_names"])
        )
        self.assertIn("sub_000000.png", captured["saved_names"])
        self.assertIn("blank.png", captured["saved_names"])
        self.assertEqual(captured["files"]["blank.png"], (1280, 60))
        self.assertEqual(captured["files"]["sub_000000.png"], (1280, 60))
        self.assertEqual(captured["files"]["sub_000150.png"], (1280, 60))

        # 151 条字幕 + 空白空档，时间轴时长之和等于视频时长，末尾再补一帧
        self.assertAlmostEqual(
            sum(dur for _, dur in captured["entries"]), 200.0, places=3
        )
        file_lines = [
            ln for ln in captured["manifest"].splitlines() if ln.startswith("file '")
        ]
        self.assertEqual(len(file_lines), len(captured["entries"]) + 1)
        self.assertIn("ffconcat version 1.0", captured["manifest"])
        self.assertEqual(progress[0][0], 0)
        self.assertEqual(progress[-1], (100, "合成完成"))

    def test_overlapping_subtitles_create_composite_frame(self):
        segments = [
            ASRDataSeg("a", 0, 2000),
            ASRDataSeg("b", 1000, 2500),
            ASRDataSeg("c", 3000, 4000),
        ]
        captured, _ = self._run_and_capture(segments, 4.0)
        names = [Path(path.replace("'\\''", "'")).name for path, _ in captured["entries"]]
        self.assertIn("blank.png", names)
        comp_names = [name for name in names if name.startswith("comp_")]
        self.assertEqual(len(comp_names), 1)
        self.assertIn(comp_names[0], captured["files"])
        self.assertEqual(captured["files"][comp_names[0]], (1280, 60))
        # 0-1 a, 1-2 a+b, 2-2.5 b, 2.5-3 blank, 3-4 c
        self.assertEqual(len(captured["entries"]), 5)

    def test_unknown_duration_omits_t_and_still_covers_subtitles(self):
        segments = [ASRDataSeg("hello", 0, 2000)]
        captured, _ = self._run_and_capture(segments, 0.0)
        cmd = captured["cmd"]
        self.assertNotIn("-t", cmd)
        self.assertAlmostEqual(
            sum(dur for _, dur in captured["entries"]), 3.0, places=3
        )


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


class RoundedOverlayProcessTest(unittest.TestCase):
    def test_error_includes_stderr_tail_and_reports_progress(self):
        process = _FakeProcess(
            [
                "frame= 10 fps=0 time=00:00:05.00 bitrate=1kbps\n",
                "x" * 2000 + "\n",
                "REAL ERROR\n",
            ],
            return_code=1,
        )
        progress = []
        with patch(
            "app.core.subtitle.rounded_renderer.subprocess.Popen",
            return_value=process,
        ):
            with self.assertRaises(RuntimeError) as ctx:
                _run_ffmpeg_overlay(
                    ["ffmpeg", "-i", "in.mp4", "out.mp4"],
                    10.0,
                    lambda pct, msg: progress.append((pct, msg)),
                )

        self.assertIn("REAL ERROR", str(ctx.exception))
        self.assertIn("字幕合成失败", str(ctx.exception))
        self.assertIn("退出码 1", str(ctx.exception))
        self.assertEqual(progress, [(65, "合成视频")])
        self.assertNotIn((100, "合成完成"), progress)

    def test_callback_exception_kills_running_process(self):
        process = _FakeProcess(["time=00:00:05.00\n"])
        with patch(
            "app.core.subtitle.rounded_renderer.subprocess.Popen",
            return_value=process,
        ):
            with self.assertRaises(RuntimeError) as ctx:
                _run_ffmpeg_overlay(
                    ["ffmpeg", "out.mp4"],
                    10.0,
                    lambda pct, msg: (_ for _ in ()).throw(RuntimeError("stop")),
                )
        self.assertEqual(str(ctx.exception), "stop")
        self.assertTrue(process.killed)


if __name__ == "__main__":
    unittest.main()
