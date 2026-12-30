import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.cli import main as cli_main
from app.core.hardsub import pipeline as P
from app.core.hardsub.config import HardsubConfig
from app.core.hardsub.region import centered_segments, detect_subtitle_region
from app.core.ocr.base import OcrEngine, OcrLine
from app.core.ocr.paddle_bridge import PaddleOcrBridgeEngine, paddle_ocr_ready

H, W = 40, 600


def _poly(x0, y0, x1, y1):
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


class _FakeEngine(OcrEngine):
    def __init__(self, texts=None):
        self._texts = texts or {}

    @property
    def name(self):
        return "fake"

    def recognize(self, image):
        marker = int(image[0, 0, 1])
        text = self._texts.get(marker, "")
        if not text:
            return []
        return [OcrLine(text=text, score=0.99, box=_poly(250, 6, 350, 34))]

    def detect(self, image):
        return []


class _ScriptedEngine(OcrEngine):
    def __init__(self, lines):
        self._lines = lines

    @property
    def name(self):
        return "scripted"

    def recognize(self, image):
        return list(self._lines)

    def detect(self, image):
        return []


class _SlowCountingEngine(_FakeEngine):
    def __init__(self, texts, lock, state):
        super().__init__(texts)
        self._lock = lock
        self._state = state

    def recognize(self, image):
        with self._lock:
            self._state["active"] += 1
            self._state["max_active"] = max(
                self._state["max_active"], self._state["active"]
            )
        try:
            time.sleep(0.04)
            return super().recognize(image)
        finally:
            with self._lock:
                self._state["active"] -= 1


def _marker_frame(marker):
    arr = np.zeros((H, W, 3), np.uint8)
    arr[0, 0, 1] = marker
    return arr


class HardsubPipelineTests(unittest.TestCase):
    def test_changed_and_blank_detection(self):
        blank = np.full((H, W), 20, np.uint8)
        a = blank.copy()
        a[10:30, 10:110] = 240
        b = blank.copy()
        b[10:30, 10:210] = 240
        self.assertTrue(P._changed(a, b, area_thr=144))
        self.assertFalse(P._changed(a, a.copy(), area_thr=144))
        self.assertTrue(P._is_blank(blank, blank_thr=43))
        self.assertFalse(P._is_blank(a, blank_thr=43))

    def test_read_lines_filters_offcenter_and_small_text(self):
        img = np.zeros((220, 1920, 3), np.uint8)
        lines = [
            OcrLine(text="中文字幕大字", score=0.99, box=_poly(700, 20, 1220, 95)),
            OcrLine(text="English smaller", score=0.99, box=_poly(740, 112, 1180, 152)),
            OcrLine(text="49:00", score=0.99, box=_poly(1780, 50, 1860, 66)),
        ]
        out = P._read_lines(
            _ScriptedEngine(lines), img, 0.6, center_tolerance=0.34, font_height=75.0
        )
        self.assertEqual([t for t, _ in out], ["中文字幕大字"])

    def test_manual_roi_keeps_small_text_and_bilingual_lines(self):
        img = np.zeros((220, 1920, 3), np.uint8)
        lines = [
            OcrLine(text="第一行", score=0.99, box=_poly(700, 20, 1220, 60)),
            OcrLine(text="second line", score=0.99, box=_poly(740, 72, 1180, 100)),
        ]
        out = P._read_lines(_ScriptedEngine(lines), img, 0.6, center_tolerance=float("inf"))
        self.assertEqual([t for t, _ in out], ["第一行", "second line"])

    def test_spacing_between_cjk_and_latin_is_restored(self):
        self.assertEqual(
            P._normalize_spacing("我们he这个项目hello world测试"),
            "我们 he 这个项目 hello world 测试",
        )
        self.assertEqual(P._normalize_spacing("第2集 2026年"), "第2集 2026年")
        self.assertEqual(P._normalize_spacing("已经 有空格"), "已经 有空格")

    def _run_pipeline(self, markers, texts, interval=0.3, **cfg_kw):
        frames = [_marker_frame(m) for m in markers]
        with (
            patch.object(P, "probe_dimensions", lambda _p: (W, H, 25.0, len(frames) * interval)),
            patch.object(
                P,
                "iter_roi_rgb",
                lambda _p, _roi, _iv: ((i * interval, f) for i, f in enumerate(frames)),
            ),
            patch.object(P, "_is_blank", lambda g, _thr: int(g[0, 0]) == 0),
            patch.object(P, "_changed", lambda a, b, _thr: int(a[0, 0]) != int(b[0, 0])),
        ):
            cfg = HardsubConfig(
                video_path="x.mp4",
                roi=(0, 0, W, H),
                roi_is_manual=True,
                sample_interval=interval,
                **cfg_kw,
            )
            cues = []
            data = P.extract_hardsub(cfg, _FakeEngine(texts), on_cue=cues.append)
            return data, cues

    def test_pipeline_splits_cues_and_sets_timeline(self):
        data, cues = self._run_pipeline(
            [0, 1, 1, 0, 2, 2, 0],
            {1: "第一句", 2: "第二句"},
        )
        self.assertEqual([s.text for s in data], ["第一句", "第二句"])
        self.assertEqual(data.segments[0].start_time, 300)
        self.assertEqual(data.segments[0].end_time, 900)
        self.assertEqual(len(cues), 2)

    def test_pipeline_filters_short_blips(self):
        data, _ = self._run_pipeline([0, 1, 0, 0], {1: "闪现"}, min_duration=1.0)
        self.assertEqual(len(data), 0)

    def test_pipeline_merges_similar_text(self):
        data, _ = self._run_pipeline(
            [0, 1, 2, 2, 0],
            {1: "今天我们讲矩阵", 2: "今天我们讲矩阵和向量"},
            text_sim_threshold=60,
        )
        self.assertEqual(len(data), 1)
        self.assertEqual(data.segments[0].text, "今天我们讲矩阵和向量")

    def test_pipeline_parallel_engines_preserve_result_and_overlap(self):
        markers = [0, 1, 1, 0, 2, 2, 0, 3, 3, 0, 4, 4, 0]
        texts = {1: "第一句", 2: "第二句", 3: "第三句", 4: "第四句"}
        frames = [_marker_frame(m) for m in markers]
        interval = 0.3
        lock = threading.Lock()
        state = {"active": 0, "max_active": 0}
        engines = [
            _SlowCountingEngine(texts, lock, state),
            _SlowCountingEngine(texts, lock, state),
        ]
        with (
            patch.object(P, "probe_dimensions", lambda _p: (W, H, 25.0, len(frames) * interval)),
            patch.object(
                P,
                "iter_roi_rgb",
                lambda _p, _roi, _iv: ((i * interval, f) for i, f in enumerate(frames)),
            ),
            patch.object(P, "_is_blank", lambda g, _thr: int(g[0, 0]) == 0),
            patch.object(P, "_changed", lambda a, b, _thr: int(a[0, 0]) != int(b[0, 0])),
        ):
            cfg = HardsubConfig(
                video_path="x.mp4",
                roi=(0, 0, W, H),
                roi_is_manual=True,
                sample_interval=interval,
            )
            data = P.extract_hardsub(cfg, engines)

        self.assertEqual(
            [s.text for s in data], ["第一句", "第二句", "第三句", "第四句"]
        )
        self.assertEqual(state["max_active"], 2)

    def test_cancel_discards_pending_ocr_batch(self):
        class CountingEngine(_FakeEngine):
            def __init__(self, texts):
                super().__init__(texts)
                self.calls = 0

            def recognize(self, image):
                self.calls += 1
                return super().recognize(image)

        engine = CountingEngine({1: "第一句"})
        state = {"seen": 0}
        interval = 0.3

        def frames():
            for i in range(10):
                state["seen"] = i + 1
                yield i * interval, _marker_frame(1)

        with (
            patch.object(P, "probe_dimensions", lambda _p: (W, H, 25.0, 10 * interval)),
            patch.object(P, "iter_roi_rgb", lambda _p, _roi, _iv: frames()),
            patch.object(P, "_is_blank", lambda g, _thr: int(g[0, 0]) == 0),
            patch.object(P, "_changed", lambda a, b, _thr: True),
        ):
            cfg = HardsubConfig(
                video_path="x.mp4",
                roi=(0, 0, W, H),
                roi_is_manual=True,
                sample_interval=interval,
            )
            data = P.extract_hardsub(
                cfg,
                engine,
                should_cancel=lambda: state["seen"] >= 2,
            )
        self.assertEqual(engine.calls, 0)
        self.assertEqual(len(data), 0)


class _FakeDetEngine(OcrEngine):
    def __init__(self, boxes_per_frame):
        self._boxes = boxes_per_frame
        self._i = 0

    @property
    def name(self):
        return "fakedet"

    def recognize(self, image):
        return []

    def detect(self, image):
        boxes = self._boxes[self._i] if self._i < len(self._boxes) else []
        self._i += 1
        return boxes


class HardsubRegionTests(unittest.TestCase):
    def test_centered_segments_drops_side_badges(self):
        boxes = [
            (380, 470, 580, 510),
            (10, 470, 120, 510),
            (820, 470, 950, 510),
        ]
        segs = centered_segments(boxes, 480.0, 30.0, center_tol=0.34)
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0][0][0], 380)

    def test_detect_region_picks_bottom_band(self):
        fw, fh = 960, 540
        frame = np.zeros((fh, fw, 3), np.uint8)
        frames = [(i * 0.5, frame) for i in range(10)]
        boxes_per_frame = []
        for i in range(10):
            sub_w = 300 + (i % 4) * 70
            sub = (330.0, 470.0, 330.0 + sub_w, 512.0)
            logo = (20.0, 20.0, 120.0, 60.0)
            boxes_per_frame.append([sub, logo])
        with (
            patch("app.core.hardsub.region.sample_frames", lambda *a, **k: frames),
            patch(
                "app.core.hardsub.region.probe_dimensions",
                lambda _p: (1920, 1080, 25.0, 30.0),
            ),
        ):
            result = detect_subtitle_region("x.mp4", _FakeDetEngine(boxes_per_frame))
        self.assertIsNotNone(result)
        _x, y, _w, _h = result.roi
        self.assertGreater(y, 1080 * 0.7)
        self.assertGreater(result.font_height, 0)


class HardsubFrameTimestampTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg"), "需要 ffmpeg")
    def test_iter_roi_uses_real_pts_for_vfr(self):
        from app.core.hardsub.frames import iter_roi_rgb

        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "vfr.mp4"
            vf = "setpts='if(lt(N,20),N/25/TB,(20/25+(N-20)/5)/TB)'"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i",
                    "testsrc2=size=320x180:rate=25:duration=1.6",
                    "-vf", vf, "-fps_mode", "vfr",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
                ],
                check=True,
            )
            pts = [t for t, _ in iter_roi_rgb(str(video), (10, 100, 300, 70), 0.5)]
        self.assertAlmostEqual(pts[0], 0.0, places=2)
        # 后半段是 5fps，真实 PTS 应继续增长到 3.8s 左右；旧的 k*step/fps 会停在 ~1.6s
        self.assertGreater(pts[-1], 3.0)
        self.assertTrue(any(2.5 < t < 3.2 for t in pts))


class PaddleBridgeTests(unittest.TestCase):
    def test_runtime_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNotNone(paddle_ocr_ready(root))
            (root / "bridge.py").write_text("# fake", encoding="utf-8")
            self.assertIsNotNone(paddle_ocr_ready(root))
            self.assertIsNone(
                paddle_ocr_ready(root, python_exe=Path(sys.executable))
            )

    def test_bridge_engine_roundtrip_with_fake_bridge(self):
        script = textwrap.dedent(
            """
            import json, sys
            for raw in sys.stdin:
                line = raw.strip()
                if not line:
                    continue
                req = json.loads(line)
                if req.get("action") == "shutdown":
                    print(json.dumps({"id": req.get("id"), "ok": True, "action": "shutdown"}), flush=True)
                    break
                if req.get("action") == "health":
                    print(json.dumps({"id": req.get("id"), "ok": True, "loaded_mode": None}), flush=True)
                    continue
                print(json.dumps({
                    "id": req.get("id"),
                    "ok": True,
                    "pages": [{
                        "blocks": [
                            {"label": "text", "content": "测试字幕-" + str(req.get("lang", "ch")),
                             "score": 0.97, "bbox": [10, 20, 110, 60]},
                        ]
                    }],
                }, ensure_ascii=False), flush=True)
            """
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bridge.py").write_text(script, encoding="utf-8")
            engine = PaddleOcrBridgeEngine(
                home=root, device="cpu", python_exe=sys.executable, lang="korean"
            )
            try:
                engine.warmup()
                lines = engine.recognize(np.zeros((80, 200, 3), np.uint8))
                self.assertEqual(len(lines), 1)
                self.assertEqual(lines[0].text, "测试字幕-korean")
                self.assertAlmostEqual(lines[0].score, 0.97)
                self.assertEqual(lines[0].bbox, (10.0, 20.0, 110.0, 60.0))
                self.assertEqual(engine.detect(np.zeros((80, 200, 3), np.uint8)), [(10.0, 20.0, 110.0, 60.0)])
            finally:
                engine.close()
            with self.assertRaises(Exception):
                PaddleOcrBridgeEngine(home=root, device="cpu", lang="invalid")


class HardsubCliTests(unittest.TestCase):
    def test_parser_and_roi(self):
        parser = cli_main.build_parser()
        args = parser.parse_args(
            [
                "extract-hardsub",
                "video.mp4",
                "--mode",
                "accurate",
                "--roi",
                "10,20,300,80",
                "--ocr-device",
                "cpu",
                "--ocr-lang",
                "korean",
                "--ocr-workers",
                "2",
                "--no-auto-region",
                "-o",
                "out.srt",
            ]
        )
        self.assertEqual(args.command, "extract-hardsub")
        self.assertEqual(args.mode, "accurate")
        self.assertEqual(args.ocr_lang, "korean")
        self.assertEqual(args.ocr_workers, 2)
        self.assertEqual(cli_main._parse_roi_arg(args.roi), (10, 20, 300, 80))
        self.assertEqual(cli_main._resolve_hardsub_device(args.ocr_device), "cpu")
        with self.assertRaises(cli_main.CliError):
            cli_main._parse_roi_arg("1,2,3")


if __name__ == "__main__":
    unittest.main()
