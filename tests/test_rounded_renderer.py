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
from app.core.subtitle.rounded_renderer import render_rounded_video


class RoundedRendererCleanupTest(unittest.TestCase):
    def test_intermediate_batch_is_deleted_after_next_batch(self):
        segments = [
            ASRDataSeg(f"line {i}", i * 1000, i * 1000 + 900)
            for i in range(151)
        ]
        data = ASRData(segments)
        run_outputs = []

        def fake_run(cmd, **kwargs):
            output = Path(cmd[-1])
            output.write_bytes(b"video")
            run_outputs.append(output)
            return SimpleNamespace(returncode=0, stderr="")

        original_unlink = Path.unlink
        unlinked = []

        def record_unlink(path_obj, *args, **kwargs):
            unlinked.append(Path(path_obj))
            return original_unlink(path_obj, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            output_path = Path(tmp) / "out.mp4"
            with (
                patch(
                    "app.core.subtitle.rounded_renderer._get_video_info",
                    return_value=(1280, 720, 200.0),
                ),
                patch(
                    "app.core.subtitle.rounded_renderer.render_subtitle_image",
                    return_value=Image.new("RGBA", (2, 2), (0, 0, 0, 0)),
                ),
                patch(
                    "app.core.subtitle.rounded_renderer.subprocess.run",
                    side_effect=fake_run,
                ),
                patch.object(Path, "unlink", record_unlink),
            ):
                render_rounded_video(
                    "input.mp4",
                    data,
                    str(output_path),
                    rounded_style={},
                    layout=SubtitleLayoutEnum.ONLY_ORIGINAL,
                )

            self.assertTrue(output_path.exists())
            self.assertEqual(len(run_outputs), 2)
            first_batch = run_outputs[0]
            self.assertIn(first_batch, unlinked)
            self.assertFalse(first_batch.exists())

    def test_ffmpeg_error_includes_stderr_tail(self):
        data = ASRData([ASRDataSeg("hello", 0, 900)])

        def failing_run(cmd, **kwargs):
            return SimpleNamespace(returncode=1, stderr="x" * 2000 + "REAL ERROR")

        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch(
                    "app.core.subtitle.rounded_renderer._get_video_info",
                    return_value=(1280, 720, 10.0),
                ),
                patch(
                    "app.core.subtitle.rounded_renderer.render_subtitle_image",
                    return_value=Image.new("RGBA", (2, 2), (0, 0, 0, 0)),
                ),
                patch(
                    "app.core.subtitle.rounded_renderer.subprocess.run",
                    side_effect=failing_run,
                ),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    render_rounded_video(
                        "input.mp4",
                        data,
                        str(Path(tmp) / "out.mp4"),
                        rounded_style={},
                        layout=SubtitleLayoutEnum.ONLY_ORIGINAL,
                    )

        self.assertIn("REAL ERROR", str(ctx.exception))
        self.assertIn("字幕合成失败", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
