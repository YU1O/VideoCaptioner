import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image

from app.core.bk_asr.asr_data import ASRData, ASRDataSeg
from app.core.entities import SubtitleLayoutEnum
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
        ):
            self.assertIn(key, data)


class StyleRenderingTest(unittest.TestCase):
    def test_wrap_text_and_font_resolution(self):
        path = resolve_font_path("Noto Sans SC")
        self.assertTrue(path and Path(path).is_file())
        font = get_font(28, "Noto Sans SC")
        lines = wrap_text("这是一段需要自动换行的中文字幕文本", font, 200, 10)
        self.assertGreater(len(lines), 1)

    def test_legacy_chinese_font_alias_resolves(self):
        path = resolve_font_path("微软雅黑")
        self.assertTrue(path and Path(path).is_file())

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


if __name__ == "__main__":
    unittest.main()