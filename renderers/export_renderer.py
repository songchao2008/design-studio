"""Multi-format exporters: multi-page PDF, ZIP bundle, and editable 16:9 PPTX."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

SLIDE_WIDTH_IN = 13.333
SLIDE_HEIGHT_IN = 7.5
CJK_FONT = "Microsoft YaHei"


def export_images_to_pdf(image_paths: list[Path], output_pdf: Path) -> Path:
    """Merge multiple PNG/JPG images into a single multi-page PDF."""
    valid_paths = [Path(p) for p in image_paths if p and Path(p).exists()]
    if not valid_paths:
        raise ValueError("没有可用于合成 PDF 的有效图片路径")

    rgb_images: list[Image.Image] = []
    try:
        for path in valid_paths:
            with Image.open(path) as img:
                if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                    rgba = img.convert("RGBA")
                    white_bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    white_bg.paste(rgba, mask=rgba.split()[3])
                    rgb_images.append(white_bg)
                else:
                    rgb_images.append(img.convert("RGB"))

        target = Path(output_pdf)
        target.parent.mkdir(parents=True, exist_ok=True)
        first, rest = rgb_images[0], rgb_images[1:]
        first.save(
            target,
            "PDF",
            resolution=144.0,
            save_all=bool(rest),
            append_images=rest,
        )
        return target
    finally:
        for im in rgb_images:
            im.close()


def export_images_to_zip(file_paths: list[Path], output_zip: Path) -> Path:
    """Bundle multiple PNGs (and optional PDF/PPTX) into a clean ZIP archive."""
    valid_paths = [Path(p) for p in file_paths if p and Path(p).exists() and Path(p).is_file()]
    if not valid_paths:
        raise ValueError("没有可用于打包 ZIP 的有效文件")

    target = Path(output_zip)
    target.parent.mkdir(parents=True, exist_ok=True)
    seen_names: set[str] = set()
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in valid_paths:
            arcname = path.name
            if arcname in seen_names:
                arcname = f"{path.stem}_{len(seen_names)}{path.suffix}"
            seen_names.add(arcname)
            zf.write(path, arcname=arcname)
    return target


def _parse_rgb(color_str: Any, fallback: tuple[int, int, int]) -> RGBColor:
    """Parse #RRGGBB or rgba(r,g,b,a) into pptx RGBColor."""
    if not isinstance(color_str, str):
        return RGBColor(*fallback)
    raw = color_str.strip()
    hex_match = re.match(r"^#([0-9a-fA-F]{6})$", raw)
    if hex_match:
        val = hex_match.group(1)
        return RGBColor(int(val[0:2], 16), int(val[2:4], 16), int(val[4:6], 16))
    short_hex = re.match(r"^#([0-9a-fA-F]{3})$", raw)
    if short_hex:
        val = short_hex.group(1)
        return RGBColor(int(val[0] * 2, 16), int(val[1] * 2, 16), int(val[2] * 2, 16))
    rgba_match = re.match(r"^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", raw, re.IGNORECASE)
    if rgba_match:
        r = min(255, max(0, int(rgba_match.group(1))))
        g = min(255, max(0, int(rgba_match.group(2))))
        b = min(255, max(0, int(rgba_match.group(3))))
        return RGBColor(r, g, b)
    return RGBColor(*fallback)


def _derive_palette(theme: dict[str, Any] | None) -> dict[str, RGBColor | bool]:
    t = theme if isinstance(theme, dict) else {}
    is_dark = bool(t.get("is_dark", True))
    if is_dark:
        return {
            "is_dark": True,
            "bg": _parse_rgb(t.get("bg_start"), (11, 18, 32)),
            "card": _parse_rgb(t.get("card_bg") if str(t.get("card_bg", "")).startswith("#") else None, (22, 33, 56)),
            "border": _parse_rgb(t.get("card_border") if str(t.get("card_border", "")).startswith("#") else None, (46, 66, 102)),
            "text_primary": _parse_rgb(t.get("text_primary"), (248, 250, 252)),
            "text_secondary": _parse_rgb(t.get("text_secondary"), (148, 163, 184)),
            "accent": _parse_rgb(t.get("accent"), (56, 189, 248)),
            "chip_bg": _parse_rgb(t.get("accent_soft") if str(t.get("accent_soft", "")).startswith("#") else None, (23, 52, 84)),
        }
    return {
        "is_dark": False,
        "bg": _parse_rgb(t.get("bg_start"), (246, 247, 250)),
        "card": _parse_rgb(t.get("card_bg") if str(t.get("card_bg", "")).startswith("#") else None, (255, 255, 255)),
        "border": _parse_rgb(t.get("card_border") if str(t.get("card_border", "")).startswith("#") else None, (216, 222, 233)),
        "text_primary": _parse_rgb(t.get("text_primary"), (18, 24, 38)),
        "text_secondary": _parse_rgb(t.get("text_secondary"), (82, 94, 114)),
        "accent": _parse_rgb(t.get("accent"), (37, 99, 235)),
        "chip_bg": _parse_rgb(t.get("accent_soft") if str(t.get("accent_soft", "")).startswith("#") else None, (219, 234, 254)),
    }


def _style_paragraph(
    paragraph: Any,
    text: str,
    font_size: int,
    color: RGBColor,
    bold: bool = False,
    align: PP_ALIGN = PP_ALIGN.LEFT,
    line_spacing: float = 1.25,
) -> None:
    paragraph.text = str(text or "")
    paragraph.alignment = align
    paragraph.line_spacing = line_spacing
    font = paragraph.font
    font.name = CJK_FONT
    font.size = Pt(font_size)
    font.bold = bold
    font.color.rgb = color


def _add_textbox(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    text: str,
    font_size: int,
    color: RGBColor,
    bold: bool = False,
    align: PP_ALIGN = PP_ALIGN.LEFT,
    line_spacing: float = 1.25,
    anchor: MSO_ANCHOR = MSO_ANCHOR.TOP,
) -> Any:
    box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = box.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = Inches(0.04)
    tf.margin_right = Inches(0.04)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)

    lines = str(text or "").splitlines() or [""]
    for i, line in enumerate(lines):
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        _style_paragraph(para, line, font_size=font_size, color=color, bold=bold, align=align, line_spacing=line_spacing)
    return box


def _add_card(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    fill_color: RGBColor,
    border_color: RGBColor,
) -> Any:
    shape = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE,
        Inches(left),
        Inches(top),
        Inches(width),
        Inches(height),
    )
    shape.adjustments[0] = 0.04
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill_color
    shape.line.color.rgb = border_color
    shape.line.width = Pt(1.0)
    return shape


def _apply_slide_background(slide: Any, bg_image: Path | None, palette: dict[str, Any]) -> None:
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = palette["bg"]

    if bg_image and Path(bg_image).exists() and Path(bg_image).is_file():
        slide.shapes.add_picture(
            str(bg_image),
            Inches(0),
            Inches(0),
            width=Inches(SLIDE_WIDTH_IN),
            height=Inches(SLIDE_HEIGHT_IN),
        )
    else:
        # Subtle top accent bar for clean commercial structure
        top_bar = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(0),
            Inches(0),
            Inches(SLIDE_WIDTH_IN),
            Inches(0.08),
        )
        top_bar.fill.solid()
        top_bar.fill.fore_color.rgb = palette["accent"]
        top_bar.line.fill.background()


def _normalize_bullets(slide_data: dict[str, Any]) -> list[tuple[str, str]]:
    raw = (
        slide_data.get("bullet_points")
        or slide_data.get("points")
        or slide_data.get("bullets")
        or slide_data.get("items")
        or []
    )
    results: list[tuple[str, str]] = []
    for item in raw:
        if isinstance(item, dict):
            heading = str(item.get("heading") or item.get("title") or item.get("tag") or "核心要点").strip()
            detail = str(item.get("detail") or item.get("desc") or item.get("description") or item.get("body") or "").strip()
            results.append((heading, detail))
        elif isinstance(item, str) and item.strip():
            text = item.strip()
            if "：" in text:
                h, d = text.split("：", 1)
                results.append((h.strip(), d.strip()))
            else:
                results.append((text[:18], text))
    return results[:4]


def _normalize_metrics(slide_data: dict[str, Any]) -> list[dict[str, str]]:
    raw = (
        slide_data.get("key_metrics")
        or slide_data.get("kpis")
        or slide_data.get("metrics")
        or []
    )
    results: list[dict[str, str]] = []
    for item in raw:
        if isinstance(item, dict):
            results.append(
                {
                    "value": str(item.get("value") or item.get("num") or "--").strip(),
                    "unit": str(item.get("unit") or "").strip(),
                    "label": str(item.get("label") or item.get("title") or "关键指标").strip(),
                    "note": str(item.get("note") or item.get("desc") or "").strip(),
                }
            )
    return results[:3]


def _render_cover_slide(slide: Any, data: dict[str, Any], palette: dict[str, Any], page_label: str) -> None:
    eyebrow = str(data.get("eyebrow") or data.get("section_index") or data.get("tag") or "EXECUTIVE DECK").strip()
    title = str(data.get("title") or "商业汇报演示文稿").strip()
    subtitle = str(data.get("subtitle") or data.get("summary") or "").strip()
    presenter = str(data.get("presenter") or data.get("footer_tag") or f"Design Studio Engine · {page_label}").strip()

    pill = _add_card(slide, 0.9, 1.35, 3.6, 0.46, palette["chip_bg"], palette["accent"])
    pill.adjustments[0] = 0.4
    _add_textbox(slide, 1.05, 1.40, 3.3, 0.36, eyebrow, font_size=13, color=palette["accent"], bold=True, anchor=MSO_ANCHOR.MIDDLE)

    accent_line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.9), Inches(2.15), Inches(1.1), Inches(0.08))
    accent_line.fill.solid()
    accent_line.fill.fore_color.rgb = palette["accent"]
    accent_line.line.fill.background()

    _add_textbox(slide, 0.9, 2.45, 11.4, 2.1, title, font_size=40, color=palette["text_primary"], bold=True, line_spacing=1.18)
    if subtitle:
        _add_textbox(slide, 0.9, 4.75, 10.6, 1.15, subtitle, font_size=20, color=palette["text_secondary"], bold=False, line_spacing=1.35)

    _add_textbox(slide, 0.9, 6.65, 11.4, 0.4, presenter, font_size=13, color=palette["text_secondary"], bold=False)


def _render_content_slide(slide: Any, data: dict[str, Any], palette: dict[str, Any], page_label: str) -> None:
    section_index = str(data.get("section_index") or page_label).strip()
    eyebrow = str(data.get("eyebrow") or "核心观点与策略拆解").strip()
    title = str(data.get("title") or "重点内容解析").strip()
    subtitle = str(data.get("subtitle") or "").strip()
    bullets = _normalize_bullets(data)
    presenter = str(data.get("presenter") or data.get("footer_tag") or "").strip()

    _add_textbox(slide, 0.8, 0.42, 4.5, 0.35, f"{section_index}  |  {eyebrow}", font_size=13, color=palette["accent"], bold=True)
    _add_textbox(slide, 10.9, 0.42, 1.6, 0.35, page_label, font_size=13, color=palette["text_secondary"], bold=True, align=PP_ALIGN.RIGHT)

    _add_textbox(slide, 0.8, 0.88, 11.7, 1.05, title, font_size=28, color=palette["text_primary"], bold=True, line_spacing=1.18)
    if subtitle:
        _add_textbox(slide, 0.8, 1.95, 11.7, 0.55, subtitle, font_size=15, color=palette["text_secondary"], bold=False)

    if not bullets:
        bullets = [("核心洞察", subtitle or "请补充结构化业务观点。")]

    top_start = 2.65 if subtitle else 2.25
    avail_h = 6.75 - top_start
    count = len(bullets)

    if count <= 3:
        gap = 0.22
        card_h = (avail_h - gap * (count - 1)) / count
        for idx, (heading, detail) in enumerate(bullets):
            y = top_start + idx * (card_h + gap)
            _add_card(slide, 0.8, y, 11.73, card_h, palette["card"], palette["border"])
            badge = _add_card(slide, 1.05, y + 0.24, 0.52, 0.42, palette["chip_bg"], palette["accent"])
            badge.adjustments[0] = 0.25
            _add_textbox(slide, 1.05, y + 0.24, 0.52, 0.42, f"0{idx + 1}", font_size=14, color=palette["accent"], bold=True, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
            _add_textbox(slide, 1.75, y + 0.18, 10.45, 0.42, heading, font_size=18, color=palette["text_primary"], bold=True)
            if detail:
                _add_textbox(slide, 1.75, y + 0.62, 10.45, max(0.45, card_h - 0.72), detail, font_size=14, color=palette["text_secondary"], line_spacing=1.3)
    else:
        col_gap = 0.35
        row_gap = 0.28
        card_w = (11.73 - col_gap) / 2
        card_h = (avail_h - row_gap) / 2
        for idx, (heading, detail) in enumerate(bullets[:4]):
            col = idx % 2
            row = idx // 2
            x = 0.8 + col * (card_w + col_gap)
            y = top_start + row * (card_h + row_gap)
            _add_card(slide, x, y, card_w, card_h, palette["card"], palette["border"])
            _add_textbox(slide, x + 0.24, y + 0.18, card_w - 0.48, 0.42, f"0{idx + 1} · {heading}", font_size=17, color=palette["text_primary"], bold=True)
            if detail:
                _add_textbox(slide, x + 0.24, y + 0.66, card_w - 0.48, max(0.6, card_h - 0.82), detail, font_size=14, color=palette["text_secondary"], line_spacing=1.3)

    if presenter:
        _add_textbox(slide, 0.8, 6.95, 11.7, 0.32, presenter, font_size=11, color=palette["text_secondary"])


def _render_data_slide(slide: Any, data: dict[str, Any], palette: dict[str, Any], page_label: str) -> None:
    section_index = str(data.get("section_index") or page_label).strip()
    eyebrow = str(data.get("eyebrow") or "关键指标与数据复盘").strip()
    title = str(data.get("title") or "业务核心数据表现").strip()
    subtitle = str(data.get("subtitle") or "").strip()
    metrics = _normalize_metrics(data)
    conclusion = str(data.get("conclusion") or data.get("takeaway") or "").strip()

    _add_textbox(slide, 0.8, 0.42, 6.0, 0.35, f"{section_index}  |  {eyebrow}", font_size=13, color=palette["accent"], bold=True)
    _add_textbox(slide, 10.9, 0.42, 1.6, 0.35, page_label, font_size=13, color=palette["text_secondary"], bold=True, align=PP_ALIGN.RIGHT)
    _add_textbox(slide, 0.8, 0.88, 11.7, 1.05, title, font_size=28, color=palette["text_primary"], bold=True, line_spacing=1.18)
    if subtitle:
        _add_textbox(slide, 0.8, 1.92, 11.7, 0.5, subtitle, font_size=15, color=palette["text_secondary"])

    if not metrics:
        bullets = _normalize_bullets(data)
        for idx, (h, d) in enumerate(bullets[:3]):
            metrics.append({"value": f"0{idx + 1}", "unit": "", "label": h, "note": d})

    if metrics:
        gap = 0.35
        card_w = (11.73 - gap * (len(metrics) - 1)) / len(metrics)
        card_top = 2.62
        card_h = 2.85 if conclusion else 3.7
        for idx, metric in enumerate(metrics):
            x = 0.8 + idx * (card_w + gap)
            _add_card(slide, x, card_top, card_w, card_h, palette["card"], palette["border"])
            val_text = f"{metric['value']}{metric['unit']}"
            _add_textbox(slide, x + 0.28, card_top + 0.32, card_w - 0.56, 0.95, val_text, font_size=42, color=palette["accent"], bold=True)
            _add_textbox(slide, x + 0.28, card_top + 1.35, card_w - 0.56, 0.48, metric["label"], font_size=17, color=palette["text_primary"], bold=True)
            if metric["note"]:
                _add_textbox(slide, x + 0.28, card_top + 1.88, card_w - 0.56, card_h - 2.05, metric["note"], font_size=13, color=palette["text_secondary"], line_spacing=1.28)

    if conclusion:
        _add_card(slide, 0.8, 5.78, 11.73, 1.05, palette["chip_bg"], palette["accent"])
        _add_textbox(slide, 1.05, 5.92, 11.2, 0.78, conclusion, font_size=15, color=palette["text_primary"], bold=False, anchor=MSO_ANCHOR.MIDDLE, line_spacing=1.25)


def export_slides_to_pptx(
    slides_data: list[dict[str, Any]],
    bg_images: list[Path | None] | None,
    output_pptx: Path,
    theme: dict[str, Any] | None = None,
) -> Path:
    """Export structured slide data into an editable 16:9 native .pptx presentation.

    Delegates to :mod:`renderers.pptx_renderer`, which implements five complementary
    native layouts (cover / split_cards / kpi_grid / timeline / closing) and shares
    its layout resolution with the HTML preview path.
    """
    if not slides_data:
        raise ValueError("slides_data 不能为空，无法生成 PPTX")

    from renderers.pptx_renderer import export_slides_to_pptx_native

    return export_slides_to_pptx_native(slides_data=slides_data, output_pptx=output_pptx, theme=theme)

    prs = Presentation()
    prs.slide_width = Inches(SLIDE_WIDTH_IN)
    prs.slide_height = Inches(SLIDE_HEIGHT_IN)
    blank_layout = prs.slide_layouts[6]

    total = len(slides_data)
    bg_list = bg_images or []

    for idx, slide_data in enumerate(slides_data):
        slide = prs.slides.add_slide(blank_layout)
        slide_theme = slide_data.get("theme") if isinstance(slide_data.get("theme"), dict) else theme
        palette = _derive_palette(slide_theme)
        bg_path = bg_list[idx] if idx < len(bg_list) else None
        _apply_slide_background(slide, bg_path, palette)

        page_no = slide_data.get("page_no") or (idx + 1)
        page_label = f"{int(page_no):02d} / {total:02d}"
        layout = str(slide_data.get("layout") or "").strip().lower()
        if not layout:
            if idx == 0:
                layout = "cover"
            elif _normalize_metrics(slide_data) or slide_data.get("conclusion"):
                layout = "data"
            else:
                layout = "content"

        if layout == "cover":
            _render_cover_slide(slide, slide_data, palette, page_label)
        elif layout in {"data", "metrics", "kpi"}:
            _render_data_slide(slide, slide_data, palette, page_label)
        else:
            _render_content_slide(slide, slide_data, palette, page_label)

    target = Path(output_pptx)
    target.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(target))
    return target
