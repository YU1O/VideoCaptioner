import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image

from app.core.bk_asr.asr_data import ASRData, ASRDataSeg
from app.core.entities import SubtitleLayoutEnum
from app.core.subtitle import font_utils
from app.core.subtitle.font_utils import get_font, resolve_font_path
from app.core.subtitle.rounded_renderer import render_preview
from app.core.subtitle.style_manager import (
    SecondaryStyle,
    StyleMode,
    SubtitleStyle,
    list_styles,
    load_style,
    style_id_from_filename,
)
from app.core.subtitle.styles import RoundedBgStyle
from app.core.subtitle.text_utils import wrap_text


class StyleManagerTest(unittest.TestCase):
    def test_bundled_and_legacy_styles_are_listed(self):
        styles = list_styles()
        keys = {(s.name, s.mode) for s in styles}
        self.assertIn(("default", StyleMode.ASS), keys)
        self.assertIn(("default", StyleMode.ROUNDED), keys)
        self.assertIn(("anime", StyleMode.ASS), keys)
        self.assertIn(("毕导科普风", StyleMode.ASS), keys)

        legacy = load_style("毕导科普风", mode="ass")
        self.assertIsNotNone(legacy)
        self.assertEqual(legacy.font_name, "微软雅黑")
        self.assertEqual(legacy.font_size, 44)

    def test_style_json_roundtrip(self):
        style = SubtitleStyle(
            name="demo",
            mode=StyleMode.ASS,
            font_name="Noto Sans SC",
            font_size=42,
            primary_color="#ffffff",
            secondary=SecondaryStyle(font_name="Noto Sans SC", font_size=30),
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ass-demo.json"
            path.write_text(
                json.dumps(style.to_json_dict(), ensure_ascii=False), encoding="utf-8"
            )
            loaded = SubtitleStyle.from_file(path)
            self.assertEqual(loaded.name, "demo")
            self.assertEqual(loaded.font_size, 42)
            self.assertEqual(loaded.secondary.font_size, 30)
            self.assertEqual(style_id_from_filename(path.name), "demo")

    def test_rounded_dict_uses_expected_keys(self):
        style = load_style("default", mode="rounded")
        self.assertIsNotNone(style)
        data = style.to_rounded_dict()
        for key in (
            "font_name",
            "font_size",
            "text_color",
            "bg_color",
            "corner_radius",
            "padding_h",
            "padding_v",
            "margin_bottom",
            "line_spacing",
            "letter_spacing",
            "max_width",
            "align",
        ):
            self.assertIn(key, data)

    def test_new_style_fields_roundtrip_and_secondary_bold(self):
        style = SubtitleStyle(
            name="demo",
            mode=StyleMode.ASS,
            font_name="Noto Sans SC",
            font_size=42,
            max_width=80,
            align="left",
            line_gap=14,
            bold=True,
            secondary=SecondaryStyle(
                font_name="Noto Sans SC", font_size=30, bold=False
            ),
        )
        data = style.to_json_dict()
        restored = SubtitleStyle.from_json(data)
        self.assertEqual(restored.max_width, 80)
        self.assertEqual(restored.align, "left")
        self.assertEqual(restored.line_gap, 14)
        self.assertFalse(restored.secondary.bold)

        ass = restored.to_ass_string()
        self.assertIn("Style: Default", ass)
        default_line = [l for l in ass.splitlines() if l.startswith("Style: Default")][0]
        sec_line = [l for l in ass.splitlines() if l.startswith("Style: Secondary")][0]
        default_parts = default_line.split(",")
        sec_parts = sec_line.split(",")
        self.assertEqual(default_parts[7], "-1")
        self.assertEqual(sec_parts[7], "0")
        self.assertEqual(default_parts[18], "1")
        self.assertNotIn("\\q1", ass)

    def test_legacy_secondary_inherits_primary_bold(self):
        style = SubtitleStyle.from_json(
            {
                "name": "legacy",
                "mode": "ass",
                "bold": True,
                "secondary": {
                    "font_name": "Arial",
                    "font_size": 30,
                    "color": "#ffffff",
                    "outline_color": "#000000",
                    "outline_width": 2,
                    "spacing": 0.8,
                },
            }
        )
        self.assertTrue(style.secondary.bold)
        self.assertEqual(style.max_width, 100)
        self.assertEqual(style.line_gap, 0)

    def test_load_style_rejects_mode_mismatch(self):
        self.assertIsNone(load_style("ass-default", mode="rounded"))
        self.assertIsNone(load_style("rounded-default", mode="ass"))
        self.assertIsNotNone(load_style("default", mode="ass"))
        self.assertIsNotNone(load_style("default", mode="rounded"))


class StyleRenderingTest(unittest.TestCase):
    def test_wrap_text_and_font_resolution(self):
        path = resolve_font_path("Noto Sans SC")
        self.assertTrue(path and Path(path).is_file())
        font = get_font(28, "Noto Sans SC")
        lines = wrap_text("这是一段需要自动换行的中文字幕文本", font, 200, spacing=10)
        self.assertGreater(len(lines), 1)

    def test_legacy_chinese_font_alias_resolves(self):
        with tempfile.TemporaryDirectory() as tmp:
            font_dir = Path(tmp)
            alias_file = font_dir / "msyh.ttc"
            alias_file.write_bytes(b"")
            with mock.patch.object(
                font_utils, "_get_system_font_dirs", return_value=(font_dir,)
            ):
                resolve_font_path.cache_clear()
                try:
                    path = resolve_font_path("微软雅黑")
                finally:
                    resolve_font_path.cache_clear()
            self.assertEqual(Path(path).resolve(), alias_file.resolve())

    def test_rounded_preview_generates_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            bg = Path(tmp) / "bg.png"
            Image.new("RGB", (640, 360), (30, 40, 50)).save(bg)
            style = RoundedBgStyle(
                font_name="Noto Sans SC",
                font_size=28,
                bg_color="#191919C8",
                text_color="#FFFFFF",
            )
            out = render_preview(
                primary_text="你好世界",
                secondary_text="Hello world",
                style=style,
                bg_image_path=str(bg),
            )
            self.assertTrue(Path(out).is_file())
            with Image.open(out) as image:
                self.assertEqual(image.size, (640, 360))
            Path(out).unlink(missing_ok=True)

    def test_asr_to_ass_accepts_layout_enum(self):
        data = ASRData(
            [
                ASRDataSeg(
                    text="Hello",
                    translated_text="你好",
                    start_time=0,
                    end_time=1000,
                )
            ]
        )
        content = data.to_ass(layout=SubtitleLayoutEnum.TRANSLATE_ON_TOP)
        self.assertIn("Style: Default", content)
        self.assertIn("Dialogue:", content)
        self.assertIn("你好", content)

    def test_asr_line_gap_sets_top_dialogue_margin(self):
        style = SubtitleStyle(
            name="gap",
            mode=StyleMode.ASS,
            font_name="Noto Sans SC",
            font_size=40,
            margin_bottom=20,
            line_gap=10,
            secondary=SecondaryStyle(font_name="Noto Sans SC", font_size=30),
        )
        data = ASRData(
            [ASRDataSeg("Hello", 0, 1000, translated_text="你好")]
        )
        content = data.to_ass(
            style_str=style.to_ass_string(),
            layout=SubtitleLayoutEnum.ORIGINAL_ON_TOP,
            line_gap=10,
        )
        default_line = [l for l in content.splitlines() if ",Default," in l][0]
        secondary_line = [l for l in content.splitlines() if ",Secondary," in l][0]
        # Dialogue: 0,start,end,Style,,MarginL,MarginR,MarginV,Effect,Text
        self.assertEqual(default_line.split(",")[7], str(20 + int(30 * 1.2) + 10))
        self.assertEqual(secondary_line.split(",")[7], "0")

    def test_preview_cache_prunes_and_reuses_content(self):
        import os
        from app.core.subtitle import preview_cache
        from app.core.subtitle.style_manager import load_style, validate_style_name

        self.assertIsNone(validate_style_name("简洁白字"))
        self.assertIsNotNone(validate_style_name("../evil"))
        self.assertIsNotNone(validate_style_name("a/b"))
        self.assertIsNotNone(validate_style_name("bad:name"))
        self.assertIsNotNone(validate_style_name("trailing."))
        self.assertIsNone(load_style("../evil"))

        with tempfile.TemporaryDirectory() as tmp:
            original_dir = preview_cache._PREVIEW_DIR
            try:
                preview_cache._PREVIEW_DIR = Path(tmp)
                paths = []
                for i in range(4):
                    path = preview_cache.preview_path(f"sig-{i}")
                    path.write_bytes(b"png")
                    os.utime(path, (1000 + i, 1000 + i))
                    paths.append(path)
                self.assertEqual(
                    preview_cache.preview_path("sig-0"), paths[0]
                )
                preview_cache.prune(keep=2)
                remaining = {p.name for p in Path(tmp).glob("*.png")}
                self.assertEqual(
                    remaining, {paths[2].name, paths[3].name}
                )
            finally:
                preview_cache._PREVIEW_DIR = original_dir

    def test_rounded_preview_cache_reuses_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            bg = Path(tmp) / "bg.png"
            Image.new("RGB", (640, 360), (30, 40, 50)).save(bg)
            style = RoundedBgStyle(
                font_name="Noto Sans SC",
                font_size=28,
                max_width=80,
                align="left",
            )
            first = render_preview(
                primary_text="缓存测试",
                secondary_text="cache",
                style=style,
                bg_image_path=str(bg),
            )
            mtime = Path(first).stat().st_mtime_ns
            second = render_preview(
                primary_text="缓存测试",
                secondary_text="cache",
                style=style,
                bg_image_path=str(bg),
            )
            self.assertEqual(first, second)
            self.assertEqual(Path(second).stat().st_mtime_ns, mtime)
            Path(first).unlink(missing_ok=True)

    def test_ass_preview_with_layout_params_and_cache(self):
        import shutil
        from app.core.subtitle.ass_renderer import render_ass_preview

        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not available")
        with tempfile.TemporaryDirectory() as tmp:
            bg = Path(tmp) / "bg.png"
            Image.new("RGB", (640, 360), (30, 40, 50)).save(bg)
            style = SubtitleStyle(
                name="preview",
                mode=StyleMode.ASS,
                font_name="Noto Sans SC",
                font_size=36,
                max_width=70,
                align="left",
                line_gap=8,
                secondary=SecondaryStyle(
                    font_name="Noto Sans SC", font_size=24, bold=False
                ),
            )
            first = render_ass_preview(
                style_str=style.to_ass_string(),
                preview_text=("原文测试", "译文测试"),
                bg_image_path=str(bg),
                width=640,
                height=360,
                line_gap=8,
            )
            self.assertTrue(Path(first).is_file())
            mtime = Path(first).stat().st_mtime_ns
            second = render_ass_preview(
                style_str=style.to_ass_string(),
                preview_text=("原文测试", "译文测试"),
                bg_image_path=str(bg),
                width=640,
                height=360,
                line_gap=8,
            )
            self.assertEqual(first, second)
            self.assertEqual(Path(second).stat().st_mtime_ns, mtime)
            Path(first).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()