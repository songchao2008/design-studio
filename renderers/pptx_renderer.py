"""Native, fully editable PPTX renderer with five complementary business layouts.

5 layouts: cover / split_cards / kpi_grid / timeline / closing.

All content is rendered with python-pptx native text boxes and vector shapes —
text is never rasterised into images, so every word stays editable in PowerPoint.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

SLIDE_WIDTH_IN = 13.333
SLIDE_HEIGHT_IN = 7.5

LAYOUT_COVER = "cover"
LAYOUT_SPLIT = "split_cards"
LAYOUT_KPI = "kpi_grid"
LAYOUT_TIMELINE = "timeline"
LAYOUT_CLOSING = "closing"

PPT_LAYOUTS: tuple[str, ...] = (
    LAYOUT_COVER,
    LAYOUT_SPLIT,
    LAYOUT_KPI,
    LAYOUT_TIMELINE,
    LAYOUT_CLOSING,
)
MIDDLE_LAYOUTS: tuple[str, ...] = (LAYOUT_SPLIT, LAYOUT_KPI, LAYOUT_TIMELINE)

# Clean business-blue default palette (light gray-blue canvas, deep blue primary).
DEFAULT_PALETTE: dict[str, str] = {
    "bg": "#F5F7FB",
    "card": "#FFFFFF",
    "border": "#DCE4F2",
    "text_primary": "#1B2432",
    "text_secondary": "#5B6B7F",
    "accent": "#1E50B5",
    "accent_soft": "#E8EFFC",
    "deep": "#14264A",
    "deep_soft": "#24406F",
    "grid": "#E9EEF7",
}

FONT_NAME = "Microsoft YaHei"


# ---------------------------------------------------------------------------
# low level helpers
# ---------------------------------------------------------------------------
def _rgb(value: Any, fallback: str) -> RGBColor:
    text = str(value or "").strip()
    if text.startswith("#") and len(text) in (4, 7):
        try:
            if len(text) == 4:
                text = "#" + "".join(ch * 2 for ch in text[1:])
            return RGBColor.from_string(text[1:].upper())
        except (ValueError, TypeError):
            pass
    return RGBColor.from_string(fallback.lstrip("#").upper())


def _build_palette(theme: dict[str, Any] | None) -> dict[str, RGBColor]:
    theme = theme if isinstance(theme, dict) else {}
    palette = {
        "bg": _rgb(theme.get("bg_start"), DEFAULT_PALETTE["bg"]),
        "card": _rgb(theme.get("card_bg"), DEFAULT_PALETTE["card"]),
        "border": _rgb(theme.get("card_border"), DEFAULT_PALETTE["border"]),
        "text_primary": _rgb(theme.get("text_primary"), DEFAULT_PALETTE["text_primary"]),
        "text_secondary": _rgb(theme.get("text_secondary"), DEFAULT_PALETTE["text_secondary"]),
        "accent": _rgb(theme.get("accent"), DEFAULT_PALETTE["accent"]),
        "accent_soft": _rgb(theme.get("accent_soft"), DEFAULT_PALETTE["accent_soft"]),
        "deep": _rgb(theme.get("deep") or theme.get("bg_end"), DEFAULT_PALETTE["deep"]),
        "deep_soft": _rgb(theme.get("deep_soft"), DEFAULT_PALETTE["deep_soft"]),
        "grid": _rgb(theme.get("grid"), DEFAULT_PALETTE["grid"]),
    }
    if str(theme.get("card_bg") or "").startswith("rgba"):
        palette["card"] = _rgb(DEFAULT_PALETTE["card"], DEFAULT_PALETTE["card"])
    if str(theme.get("card_border") or "").startswith("rgba"):
        palette["border"] = _rgb(DEFAULT_PALETTE["border"], DEFAULT_PALETTE["border"])
    return palette


def _set_run_font(run: Any, name: str = FONT_NAME) -> None:
    run.font.name = name
    try:
        rpr = run._r.get_or_add_rPr()  # noqa: SLF001 - python-pptx has no public API
        for tag in ("a:latin", "a:ea"):
            el = rpr.find(qn(tag))
            if el is None:
                el = rpr.makeelement(qn(tag), {})
                rpr.append(el)
            el.set("typeface", name)
    except Exception:  # pragma: no cover - font fallback must never break export
        pass


def _add_rect(
    slide: Any,
    x: float,
    y: float,
    w: float,
    h: float,
    fill: RGBColor | None = None,
    line: RGBColor | None = None,
    line_w: float = 0.75,
    shape: Any = MSO_SHAPE.RECTANGLE,
    radius: float | None = None,
) -> Any:
    sp = slide.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    if fill is None:
        sp.fill.background()
    else:
        sp.fill.solid()
        sp.fill.fore_color.rgb = fill
    if line is None:
        sp.line.fill.background()
    else:
        sp.line.color.rgb = line
        sp.line.width = Pt(line_w)
    try:
        sp.shadow.inherit = False
    except Exception:  # pragma: no cover
        pass
    if radius is not None and shape in (MSO_SHAPE.ROUNDED_RECTANGLE,):
        try:
            sp.adjustments[0] = radius
        except Exception:  # pragma: no cover
            pass
    sp.text_frame.word_wrap = True
    return sp


def _add_text(
    slide: Any,
    x: float,
    y: float,
    w: float,
    h: float,
    text: str,
    size: float = 14,
    color: RGBColor | None = None,
    bold: bool = False,
    align: Any = PP_ALIGN.LEFT,
    anchor: Any = MSO_ANCHOR.TOP,
    line_spacing: float = 1.25,
    letter_spacing: float | None = None,
) -> Any:
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = box.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = 0
    tf.margin_right = 0
    tf.margin_top = 0
    tf.margin_bottom = 0
    lines = str(text or "").split("\n")
    for idx, line in enumerate(lines):
        para = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        para.alignment = align
        para.line_spacing = line_spacing
        run = para.add_run()
        run.text = line
        run.font.size = Pt(size)
        run.font.bold = bold
        if color is not None:
            run.font.color.rgb = color
        _set_run_font(run)
        if letter_spacing:
            try:
                run._r.get_or_add_rPr().set("spc", str(int(letter_spacing * 100)))  # noqa: SLF001
            except Exception:  # pragma: no cover
                pass
    return box


def _apply_canvas(slide: Any, palette: dict[str, RGBColor]) -> None:
    _add_rect(slide, 0, 0, SLIDE_WIDTH_IN, SLIDE_HEIGHT_IN, fill=palette["bg"])
    # native vector grid, subtle gray-blue — no image texture involved
    step_x = SLIDE_WIDTH_IN / 12
    for i in range(1, 12):
        _add_rect(slide, i * step_x, 0, 0.008, SLIDE_HEIGHT_IN, fill=palette["grid"])
    step_y = SLIDE_HEIGHT_IN / 8
    for i in range(1, 8):
        _add_rect(slide, 0, i * step_y, SLIDE_WIDTH_IN, 0.008, fill=palette["grid"])


def _slide_header(slide: Any, data: dict[str, Any], palette: dict[str, RGBColor], page_label: str) -> None:
    _add_rect(slide, 0, 0, SLIDE_WIDTH_IN, 0.09, fill=palette["accent"])
    section = str(data.get("section_index") or "").strip()
    eyebrow = str(data.get("eyebrow") or data.get("badge") or "EXECUTIVE BRIEF").strip()
    left = f"{section}　·　{eyebrow}" if section else eyebrow
    _add_text(slide, 0.8, 0.34, 7.8, 0.3, left, 10, palette["accent"], bold=True, letter_spacing=1.2)
    _add_text(slide, 10.4, 0.34, 2.13, 0.3, page_label, 10, palette["text_secondary"], bold=True, align=PP_ALIGN.RIGHT)
    _add_rect(slide, 0.8, 0.78, 11.73, 0.012, fill=palette["border"])


def _slide_footer(slide: Any, data: dict[str, Any], palette: dict[str, RGBColor]) -> None:
    presenter = str(data.get("presenter") or data.get("meta") or "").strip()
    _add_rect(slide, 0.8, 6.93, 11.73, 0.012, fill=palette["border"])
    _add_text(slide, 0.8, 7.04, 7.2, 0.26, presenter, 8.5, palette["text_secondary"])
    _add_text(
        slide,
        7.6,
        7.04,
        4.93,
        0.26,
        "DESIGN STUDIO ENGINE  ·  16:9",
        8.5,
        palette["text_secondary"],
        align=PP_ALIGN.RIGHT,
    )


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _bullets(data: dict[str, Any]) -> list[dict[str, str]]:
    raw = data.get("bullet_points") or data.get("points") or data.get("bullets") or []
    result: list[dict[str, str]] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                heading = str(item.get("heading") or item.get("title") or item.get("label") or "").strip()
                detail = str(item.get("detail") or item.get("desc") or item.get("text") or "").strip()
                if heading or detail:
                    result.append({"heading": heading or detail, "detail": detail})
            else:
                text = str(item or "").strip()
                if text:
                    result.append({"heading": text, "detail": ""})
    return result


def _metrics(data: dict[str, Any]) -> list[dict[str, str]]:
    raw = data.get("key_metrics") or data.get("metrics") or data.get("kpis") or []
    result: list[dict[str, str]] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            value = str(item.get("value") or item.get("number") or "").strip()
            if not value:
                continue
            result.append(
                {
                    "value": value,
                    "unit": str(item.get("unit") or "").strip(),
                    "label": str(item.get("label") or item.get("title") or "关键指标").strip(),
                    "note": str(item.get("note") or item.get("desc") or "").strip(),
                }
            )
    return result[:4]


def _steps(data: dict[str, Any]) -> list[dict[str, str]]:
    raw = data.get("steps") or data.get("phases") or data.get("roadmap") or []
    result: list[dict[str, str]] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                title = str(item.get("title") or item.get("label") or "").strip()
                if not (title or item.get("desc")):
                    continue
                result.append(
                    {
                        "phase": str(item.get("phase") or item.get("time") or item.get("period") or "").strip(),
                        "title": title or "阶段目标",
                        "desc": str(item.get("desc") or item.get("detail") or item.get("text") or "").strip(),
                    }
                )
    return result[:4]


def _actions(data: dict[str, Any]) -> list[dict[str, str]]:
    raw = data.get("actions") or data.get("next_steps") or []
    result: list[dict[str, str]] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                label = str(item.get("label") or item.get("title") or "").strip()
                if not (label or item.get("desc")):
                    continue
                result.append(
                    {
                        "time": str(item.get("time") or item.get("phase") or "").strip(),
                        "label": label or "下一步行动",
                        "desc": str(item.get("desc") or item.get("detail") or "").strip(),
                    }
                )
    return result[:3]


# ---------------------------------------------------------------------------
# layout normalisation (shared with the HTML preview path)
# ---------------------------------------------------------------------------
_LAYOUT_ALIASES = {
    "cover_page": LAYOUT_COVER,
    "cover": LAYOUT_COVER,
    "title": LAYOUT_COVER,
    "split": LAYOUT_SPLIT,
    "split_cards": LAYOUT_SPLIT,
    "content": LAYOUT_SPLIT,
    "points": LAYOUT_SPLIT,
    "two_column": LAYOUT_SPLIT,
    "kpi": LAYOUT_KPI,
    "kpi_grid": LAYOUT_KPI,
    "data": LAYOUT_KPI,
    "metrics": LAYOUT_KPI,
    "dashboard": LAYOUT_KPI,
    "timeline": LAYOUT_TIMELINE,
    "roadmap": LAYOUT_TIMELINE,
    "process": LAYOUT_TIMELINE,
    "closing": LAYOUT_CLOSING,
    "summary": LAYOUT_CLOSING,
    "end": LAYOUT_CLOSING,
    "cta": LAYOUT_CLOSING,
}


def _canonical_layout(value: Any) -> str:
    key = str(value or "").strip().lower()
    return _LAYOUT_ALIASES.get(key, "")


def _infer_middle_layout(page: dict[str, Any]) -> str:
    if _metrics(page):
        return LAYOUT_KPI
    if _steps(page):
        return LAYOUT_TIMELINE
    return LAYOUT_SPLIT


def resolve_layout_sequence(pages: list[dict[str, Any]]) -> list[str]:
    """Force cover first, closing last, and never repeat a layout on adjacent pages."""
    total = len(pages)
    if total == 0:
        return []

    layouts = [_canonical_layout(p.get("layout_type") or p.get("layout")) for p in pages]

    if total == 1:
        return [LAYOUT_COVER]
    if total == 2:
        return [LAYOUT_COVER, LAYOUT_CLOSING]

    layouts[0] = LAYOUT_COVER
    layouts[-1] = LAYOUT_CLOSING

    middle_slots = total - 2
    assigned: list[str] = []
    for offset in range(middle_slots):
        page = pages[offset + 1]
        candidate = layouts[offset + 1]
        if candidate not in MIDDLE_LAYOUTS:
            candidate = _infer_middle_layout(page)
        # guarantee coverage when there are exactly three middle slots
        if middle_slots == 3:
            candidate = MIDDLE_LAYOUTS[offset]
        prev = LAYOUT_COVER if offset == 0 else assigned[-1]
        if candidate == prev:
            for alt in MIDDLE_LAYOUTS:
                if alt != prev and alt not in assigned:
                    candidate = alt
                    break
            else:
                for alt in MIDDLE_LAYOUTS:
                    if alt != prev:
                        candidate = alt
                        break
        assigned.append(candidate)

    if middle_slots >= 3:
        missing = [layout for layout in MIDDLE_LAYOUTS if layout not in assigned]
        for idx, layout in enumerate(missing):
            target = idx + 1
            while target < total - 1 and assigned[target] == layout:
                target += 1
            if target < total - 1:
                assigned[target] = layout

    return [LAYOUT_COVER, *assigned, LAYOUT_CLOSING]


def _fill_layout_defaults(page: dict[str, Any], layout: str, page_no: int, total: int) -> dict[str, Any]:
    data = dict(page)
    data["page_no"] = page_no
    data["layout_type"] = layout
    data["layout"] = layout
    data["style_key"] = layout
    data.setdefault("section_index", f"{page_no:02d} / {total:02d}")
    data.setdefault("page_indicator", f"{page_no:02d} / {total:02d}")
    data.setdefault("presenter", "Design Studio Engine · 商业汇报专版")

    bullets = _bullets(data)
    if layout == LAYOUT_COVER:
        data.setdefault("title", "商业汇报演示文稿")
        data.setdefault("subtitle", "面向管理层的核心结论与行动方案")
        data.setdefault("badge", data.get("eyebrow") or "EXECUTIVE BRIEFING")
        data.setdefault("meta", data.get("presenter") or "战略与业务增长中心 · 2026")
    elif layout == LAYOUT_SPLIT:
        data.setdefault("title", "现状诊断与对应解决方案")
        if not bullets:
            data["bullet_points"] = [
                {"heading": "业务现状", "detail": "梳理当前流程中的关键瓶颈与低效环节。"},
                {"heading": "核心矛盾", "detail": "明确制约效率与交付质量的主要问题。"},
            ]
            bullets = _bullets(data)
        cards = data.get("cards") or data.get("right_points")
        if not isinstance(cards, list) or not cards:
            cards = [
                {"heading": f"对应方案 0{idx + 1}", "detail": item.get("detail") or item.get("heading")}
                for idx, item in enumerate(bullets[:3])
            ]
        data["cards"] = [
            {
                "heading": str(c.get("heading") or c.get("title") or "关键举措").strip(),
                "detail": str(c.get("detail") or c.get("desc") or "").strip(),
            }
            if isinstance(c, dict)
            else {"heading": str(c), "detail": ""}
            for c in cards[:3]
        ]
    elif layout == LAYOUT_KPI:
        data.setdefault("title", "核心指标与量化成果")
        if not _metrics(data):
            data["key_metrics"] = [
                {"value": f"0{idx + 1}", "unit": "", "label": item["heading"], "note": item.get("detail", "")}
                for idx, item in enumerate(bullets[:3])
            ]
        data.setdefault("conclusion", "核心结论：以上指标已达成阶段性目标，建议按计划持续推进。")
    elif layout == LAYOUT_TIMELINE:
        data.setdefault("title", "实施路线图与阶段计划")
        data.setdefault("subtitle", "按阶段推进，每阶段设定明确交付物与验收标准。")
        if not _steps(data):
            source = bullets[:4] or [
                {"heading": "启动准备", "detail": "完成需求对齐与资源准备。"},
                {"heading": "试点运行", "detail": "小范围验证并收集反馈。"},
                {"heading": "全面推广", "detail": "复制成功经验并常态化运营。"},
            ]
            data["steps"] = [
                {"phase": f"第 {idx + 1} 阶段", "title": item["heading"], "desc": item.get("detail", "")}
                for idx, item in enumerate(source[:4])
            ]
    elif layout == LAYOUT_CLOSING:
        data.setdefault("headline", data.get("title") or "把重复劳动交给智能体，让团队专注高价值决策")
        data.setdefault("subtext", data.get("subtitle") or "建议本周启动需求对齐，两周内交付首个可运行工作流。")
        if not _actions(data):
            source = bullets[:3] or _steps(data)[:3]
            data["actions"] = [
                {
                    "time": ["下周", "14 天", "90 天"][min(idx, 2)],
                    "label": item.get("heading") or item.get("title") or "下一步行动",
                    "desc": item.get("detail") or item.get("desc") or "",
                }
                for idx, item in enumerate(source[:3])
            ]
    return data


def normalize_ppt_pages(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Canonicalise layout types + fill field contracts so preview & pptx never diverge."""
    if not pages:
        return []
    total = len(pages)
    sequence = resolve_layout_sequence(pages)
    normalized: list[dict[str, Any]] = []
    for idx, page in enumerate(pages):
        normalized.append(_fill_layout_defaults(page, sequence[idx], idx + 1, total))
    return normalized


# ---------------------------------------------------------------------------
# slide renderers
# ---------------------------------------------------------------------------
def _render_cover_slide(slide: Any, data: dict[str, Any], palette: dict[str, RGBColor], page_label: str) -> None:
    panel_x = 8.05
    _add_rect(slide, panel_x, 0, SLIDE_WIDTH_IN - panel_x, SLIDE_HEIGHT_IN, fill=palette["deep"])
    _add_rect(slide, panel_x, 0, 0.07, SLIDE_HEIGHT_IN, fill=palette["accent_soft"])
    # decorative geometry (vector only)
    for offset in range(3):
        _add_rect(slide, panel_x + 0.55, 1.05 + offset * 0.16, 1.55 - offset * 0.4, 0.022, fill=palette["deep_soft"])
    _add_rect(slide, panel_x + 0.55, 2.05, 2.05, 2.05, fill=None, line=palette["deep_soft"], line_w=1.0)
    _add_rect(slide, panel_x + 1.35, 2.85, 2.05, 2.05, fill=None, line=palette["accent"], line_w=1.0)
    year = str(data.get("year") or _dt.date.today().year)
    _add_text(
        slide,
        panel_x + 0.35,
        5.05,
        SLIDE_WIDTH_IN - panel_x - 0.5,
        1.25,
        year,
        66,
        palette["deep_soft"],
        bold=True,
        align=PP_ALIGN.RIGHT,
        line_spacing=1.0,
    )
    _add_text(
        slide,
        panel_x + 0.55,
        6.62,
        4.2,
        0.3,
        "BUSINESS REVIEW",
        9,
        palette["accent_soft"],
        bold=True,
        letter_spacing=2.0,
    )

    badge = str(data.get("badge") or data.get("eyebrow") or "EXECUTIVE BRIEFING").strip()
    _add_rect(slide, 0.85, 1.02, 3.05, 0.4, fill=palette["accent_soft"], shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.5)
    _add_text(slide, 0.85, 1.02, 3.05, 0.4, badge, 9.5, palette["accent"], bold=True, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE, letter_spacing=1.2)

    _add_text(
        slide,
        0.85,
        1.78,
        6.75,
        2.55,
        str(data.get("title") or "商业汇报演示文稿"),
        39,
        palette["text_primary"],
        bold=True,
        line_spacing=1.12,
    )
    _add_rect(slide, 0.85, 4.55, 1.25, 0.055, fill=palette["accent"])
    subtitle = str(data.get("subtitle") or "").strip()
    if subtitle:
        _add_text(slide, 0.85, 4.85, 6.55, 1.15, subtitle, 16, palette["text_secondary"], line_spacing=1.5)
    meta = str(data.get("meta") or data.get("presenter") or "").strip()
    if meta:
        _add_text(slide, 0.85, 6.35, 6.6, 0.3, meta, 10.5, palette["text_secondary"], bold=True)


def _render_split_cards_slide(slide: Any, data: dict[str, Any], palette: dict[str, RGBColor], page_label: str) -> None:
    _slide_header(slide, data, palette, page_label)
    _add_text(slide, 0.8, 0.95, 11.7, 0.55, str(data.get("title") or "现状诊断与解决方案"), 25, palette["text_primary"], bold=True, line_spacing=1.15)
    subtitle = str(data.get("subtitle") or "").strip()
    if subtitle:
        _add_text(slide, 0.8, 1.52, 11.5, 0.35, subtitle, 12, palette["text_secondary"])

    bullets = _bullets(data)
    cards = data.get("cards") if isinstance(data.get("cards"), list) else []
    top = 2.05
    bottom = 6.72

    left_w = 5.15
    count = max(len(bullets), 1)
    item_h = (bottom - top) / count
    for idx, item in enumerate(bullets):
        y = top + idx * item_h
        _add_rect(slide, 0.8, y + 0.18, 0.38, 0.38, fill=palette["accent"], shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.22)
        _add_text(slide, 0.8, y + 0.18, 0.38, 0.38, f"{idx + 1}", 11.5, palette["card"], bold=True, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
        _add_text(slide, 1.33, y + 0.14, left_w - 0.53, 0.36, str(item["heading"]), 15, palette["text_primary"], bold=True)
        if item.get("detail"):
            _add_text(slide, 1.33, y + 0.56, left_w - 0.53, item_h - 0.7, item["detail"], 10.5, palette["text_secondary"], line_spacing=1.4)
        if idx < count - 1:
            _add_rect(slide, 1.33, y + item_h - 0.06, left_w - 0.53, 0.01, fill=palette["border"])

    _add_rect(slide, 6.2, top, 0.012, bottom - top, fill=palette["border"])

    right_x = 6.6
    right_w = 5.93
    card_count = max(len(cards), 1)
    gap = 0.22
    card_h = (bottom - top - gap * (card_count - 1)) / card_count
    for idx, card in enumerate(cards):
        y = top + idx * (card_h + gap)
        _add_rect(slide, right_x, y, right_w, card_h, fill=palette["card"], line=palette["border"], line_w=0.9, shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.05)
        _add_rect(slide, right_x, y + 0.16, 0.07, card_h - 0.32, fill=palette["accent"])
        _add_text(slide, right_x + 0.3, y + 0.17, right_w - 0.55, 0.32, str(card.get("heading") or "关键举措"), 12.5, palette["text_primary"], bold=True)
        detail = str(card.get("detail") or "").strip()
        if detail:
            _add_text(slide, right_x + 0.3, y + 0.56, right_w - 0.55, card_h - 0.72, detail, 10, palette["text_secondary"], line_spacing=1.4)

    _slide_footer(slide, data, palette)


def _render_kpi_grid_slide(slide: Any, data: dict[str, Any], palette: dict[str, RGBColor], page_label: str) -> None:
    _slide_header(slide, data, palette, page_label)
    _add_text(slide, 0.8, 0.95, 11.7, 0.55, str(data.get("title") or "核心指标与量化成果"), 25, palette["text_primary"], bold=True, line_spacing=1.15)
    subtitle = str(data.get("subtitle") or "").strip()
    if subtitle:
        _add_text(slide, 0.8, 1.52, 11.5, 0.35, subtitle, 12, palette["text_secondary"])

    metrics = _metrics(data)
    if not metrics:
        metrics = [{"value": "—", "unit": "", "label": "待补充指标", "note": ""}]
    count = len(metrics)
    gap = 0.3
    card_w = (11.73 - gap * (count - 1)) / count
    card_top = 2.1
    card_h = 3.0
    for idx, metric in enumerate(metrics):
        x = 0.8 + idx * (card_w + gap)
        _add_rect(slide, x, card_top, card_w, card_h, fill=palette["card"], line=palette["border"], line_w=0.9, shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.05)
        _add_rect(slide, x + 0.34, card_top, card_w - 0.68, 0.07, fill=palette["accent"])
        _add_text(slide, x + 0.34, card_top + 0.3, card_w - 0.68, 0.26, f"KPI 0{idx + 1}", 8.5, palette["text_secondary"], bold=True, letter_spacing=1.2)
        value = metric["value"] + metric["unit"]
        _add_text(slide, x + 0.34, card_top + 0.62, card_w - 0.68, 0.95, value, 40, palette["accent"], bold=True, line_spacing=1.0)
        _add_text(slide, x + 0.34, card_top + 1.6, card_w - 0.68, 0.6, metric["label"], 13.5, palette["text_primary"], bold=True, line_spacing=1.2)
        if metric["note"]:
            _add_text(slide, x + 0.34, card_top + 2.18, card_w - 0.68, 0.62, metric["note"], 9.5, palette["text_secondary"], line_spacing=1.35)
        _add_rect(slide, x + 0.34, card_top + 2.78, card_w - 0.68, 0.055, fill=palette["accent_soft"])
        _add_rect(slide, x + 0.34, card_top + 2.78, (card_w - 0.68) * 0.78, 0.055, fill=palette["accent"])

    conclusion = str(data.get("conclusion") or "").strip()
    if conclusion:
        _add_rect(slide, 0.8, 5.55, 11.73, 0.95, fill=palette["accent_soft"], shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.06)
        _add_rect(slide, 0.8, 5.55, 0.08, 0.95, fill=palette["accent"])
        _add_text(slide, 1.08, 5.55, 11.2, 0.95, conclusion, 12.5, palette["text_primary"], bold=False, anchor=MSO_ANCHOR.MIDDLE, line_spacing=1.35)

    _slide_footer(slide, data, palette)


def _render_timeline_slide(slide: Any, data: dict[str, Any], palette: dict[str, RGBColor], page_label: str) -> None:
    _slide_header(slide, data, palette, page_label)
    _add_text(slide, 0.8, 0.95, 11.7, 0.55, str(data.get("title") or "实施路线图与阶段计划"), 25, palette["text_primary"], bold=True, line_spacing=1.15)
    lead = str(data.get("subtitle") or data.get("lead") or "").strip()
    if lead:
        _add_text(slide, 0.8, 1.52, 11.5, 0.35, lead, 12, palette["text_secondary"])

    steps = _steps(data)
    if not steps:
        steps = [
            {"phase": "第 1 阶段", "title": "启动准备", "desc": "完成需求对齐与资源准备。"},
            {"phase": "第 2 阶段", "title": "试点运行", "desc": "小范围验证并收集反馈。"},
            {"phase": "第 3 阶段", "title": "全面推广", "desc": "复制经验并常态化运营。"},
        ]
    steps = steps[:4]
    count = len(steps)
    gap = 0.3
    card_w = (11.73 - gap * (count - 1)) / count
    area_left = 0.8
    axis_y = 2.62
    _add_rect(slide, area_left + card_w / 2, axis_y - 0.022, 11.73 - card_w, 0.045, fill=palette["border"])
    progress_w = (count - 1) * (card_w + gap)
    _add_rect(slide, area_left + card_w / 2, axis_y - 0.022, progress_w, 0.045, fill=palette["accent"])

    card_top = 3.0
    card_h = 3.25
    for idx, step in enumerate(steps):
        x = area_left + idx * (card_w + gap)
        cx = x + card_w / 2
        _add_rect(slide, cx - 0.022, axis_y + 0.2, 0.045, card_top - axis_y - 0.2, fill=palette["border"])
        _add_rect(slide, cx - 0.23, axis_y - 0.23, 0.46, 0.46, fill=palette["accent"], shape=MSO_SHAPE.OVAL)
        _add_text(slide, cx - 0.23, axis_y - 0.23, 0.46, 0.46, f"{idx + 1:02d}", 10, palette["card"], bold=True, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)

        _add_rect(slide, x, card_top, card_w, card_h, fill=palette["card"], line=palette["border"], line_w=0.9, shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.05)
        _add_rect(slide, x, card_top, card_w, 0.075, fill=palette["accent"])
        phase = str(step.get("phase") or f"第 {idx + 1} 阶段").strip()
        _add_text(slide, x + 0.26, card_top + 0.3, card_w - 0.52, 0.3, phase, 10, palette["accent"], bold=True, letter_spacing=0.6)
        _add_text(slide, x + 0.26, card_top + 0.68, card_w - 0.52, 0.62, str(step.get("title") or "阶段目标"), 15, palette["text_primary"], bold=True, line_spacing=1.2)
        desc = str(step.get("desc") or "").strip()
        if desc:
            _add_text(slide, x + 0.26, card_top + 1.38, card_w - 0.52, card_h - 1.6, desc, 10, palette["text_secondary"], line_spacing=1.45)

    _slide_footer(slide, data, palette)


def _render_closing_slide(slide: Any, data: dict[str, Any], palette: dict[str, RGBColor], page_label: str) -> None:
    _add_rect(slide, 0, 0, 7.95, SLIDE_HEIGHT_IN, fill=palette["deep"])
    _add_rect(slide, 7.95, 0, 0.07, SLIDE_HEIGHT_IN, fill=palette["accent_soft"])
    for offset in range(3):
        _add_rect(slide, 0.9, 0.75 + offset * 0.14, 1.4 - offset * 0.35, 0.022, fill=palette["deep_soft"])

    _add_text(slide, 0.9, 1.25, 4.0, 0.3, "NEXT STEP / 行动号召", 9.5, palette["accent_soft"], bold=True, letter_spacing=2.0)
    _add_text(
        slide,
        0.9,
        1.85,
        6.3,
        2.7,
        str(data.get("headline") or data.get("title") or "把重复劳动交给智能体"),
        32,
        palette["card"],
        bold=True,
        line_spacing=1.25,
    )
    subtext = str(data.get("subtext") or data.get("subtitle") or "").strip()
    if subtext:
        _add_text(slide, 0.9, 4.75, 6.2, 1.0, subtext, 13, palette["accent_soft"], line_spacing=1.5)
    _add_rect(slide, 0.9, 6.35, 1.1, 0.05, fill=palette["accent"])
    _add_text(slide, 0.9, 6.55, 6.2, 0.3, str(data.get("presenter") or "Design Studio Engine"), 9, palette["accent_soft"])

    actions = _actions(data)
    if not actions:
        actions = [
            {"time": "下周", "label": "需求对齐", "desc": "召集业务部门确认场景与验收标准。"},
            {"time": "14 天", "label": "首个工作流上线", "desc": "交付可运行自动化流程并灰度验证。"},
        ]
    top = 1.0
    gap = 0.26
    card_h = (5.9 - gap * (len(actions) - 1)) / len(actions)
    for idx, action in enumerate(actions):
        y = top + idx * (card_h + gap)
        _add_rect(slide, 8.45, y, 4.1, card_h, fill=palette["card"], line=palette["border"], line_w=0.9, shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.06)
        _add_rect(slide, 8.45, y + 0.16, 0.07, card_h - 0.32, fill=palette["accent"])
        time_label = str(action.get("time") or f"0{idx + 1}").strip()
        _add_rect(slide, 8.72, y + 0.18, 0.95, 0.3, fill=palette["accent_soft"], shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.5)
        _add_text(slide, 8.72, y + 0.18, 0.95, 0.3, time_label, 8.5, palette["accent"], bold=True, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
        _add_text(slide, 9.8, y + 0.16, 2.55, 0.34, str(action.get("label") or "下一步行动"), 12, palette["text_primary"], bold=True)
        desc = str(action.get("desc") or "").strip()
        if desc:
            _add_text(slide, 8.72, y + 0.6, 3.6, card_h - 0.75, desc, 9.5, palette["text_secondary"], line_spacing=1.4)

    _add_text(slide, 8.45, 7.04, 4.1, 0.26, page_label, 8.5, palette["text_secondary"], align=PP_ALIGN.RIGHT)


_RENDERERS = {
    LAYOUT_COVER: _render_cover_slide,
    LAYOUT_SPLIT: _render_split_cards_slide,
    LAYOUT_KPI: _render_kpi_grid_slide,
    LAYOUT_TIMELINE: _render_timeline_slide,
    LAYOUT_CLOSING: _render_closing_slide,
}


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------
def _resolve_hybrid_font_name(font_family: str) -> tuple[str, bool]:
    """Map browser CSS font-family to Windows PPT font without matching 'sans-serif' as 'serif'."""
    tokens = [t.strip().strip("\"'").lower() for t in str(font_family or "").split(",") if t.strip()]
    primary = tokens[0] if tokens else ""
    is_condensed = any(k in primary for k in ("smiley", "condensed", "narrow", "din", "bebas", "oswald"))
    is_serif = (
        bool(primary)
        and "sans" not in primary
        and any(k in primary for k in ("song", "simsun", "nsimsun", "fangsong", "kai", "ming", "serif"))
    )
    return ("SimSun" if is_serif else FONT_NAME), is_condensed


def _ensure_pictures_at_bottom(slide: Any) -> None:
    """Guarantee every <p:pic> element sits before all <p:sp> textboxes in spTree (bottom Z-order)."""
    try:
        sp_tree = slide.shapes._spTree  # noqa: SLF001 - python-pptx XML tree order
        pics = [el for el in list(sp_tree) if el.tag.endswith("}pic")]
        if not pics:
            return
        insert_after = sp_tree.find(qn("p:grpSpPr"))
        for pic in pics:
            sp_tree.remove(pic)
        if insert_after is not None:
            idx = list(sp_tree).index(insert_after) + 1
            for offset, pic in enumerate(pics):
                sp_tree.insert(idx + offset, pic)
        else:
            for offset, pic in enumerate(pics):
                sp_tree.insert(offset, pic)
    except Exception:  # pragma: no cover - defensive Z-order guard
        pass


def export_hybrid_slides_to_pptx(
    slides_assets: list[dict[str, Any]],
    output_path: Any,
    canvas_w: int = 1280,
    canvas_h: int = 720,
) -> Any:
    """Assemble hybrid slides: full-bleed text-free background PNG + native editable text boxes.

    Every slide is a 16:9 native canvas whose only raster asset is the decoration/SVG
    background; all copy stays 100% editable in PowerPoint / WPS.
    """
    from pathlib import Path

    if not slides_assets:
        raise ValueError("slides_assets 不能为空，无法生成混合 PPTX")

    canvas_w = max(1, int(canvas_w))
    canvas_h = max(1, int(canvas_h))
    prs = Presentation()
    prs.slide_width = Inches(13.333333)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    width_in = prs.slide_width / 914400
    height_in = prs.slide_height / 914400

    for asset in slides_assets:
        slide = prs.slides.add_slide(blank_layout)
        bg_path = Path(str(asset.get("bg_png_path") or ""))
        if bg_path.exists():
            slide.shapes.add_picture(
                str(bg_path),
                left=0,
                top=0,
                width=prs.slide_width,
                height=prs.slide_height,
            )

        for block in asset.get("text_blocks") or []:
            if not isinstance(block, dict):
                continue
            text = str(block.get("text") or "").strip("\n")
            if not text.strip():
                continue
            try:
                bx = float(block.get("x") or 0)
                by = float(block.get("y") or 0)
                bw = max(4.0, float(block.get("w") or 0))
                bh = max(4.0, float(block.get("h") or 0))
            except (TypeError, ValueError):
                continue

            font_name, is_condensed = _resolve_hybrid_font_name(str(block.get("font_family") or ""))
            raw_size = float(block.get("font_size_px") or 16)
            font_pt = max(8.0, round(raw_size * 0.75, 1))
            line_px = float(block.get("line_height_px") or raw_size * 1.4)
            is_single_line = ("\n" not in text) and (bh <= line_px * 1.55)

            # Condensed web fonts (e.g. SmileySans) measure ~30% narrower in Chromium than
            # Microsoft YaHei in PowerPoint/WPS; widen boxes so titles & KPIs never wrap unexpectedly.
            w_scale = 1.38 if is_condensed else (1.14 if is_single_line else 1.08)
            h_scale = 1.18 if is_single_line else 1.12

            orig_left_in = max(0.0, bx / canvas_w * width_in)
            orig_top_in = max(0.0, by / canvas_h * height_in)
            orig_w_in = max(0.06, bw / canvas_w * width_in)
            target_w_in = max(orig_w_in, orig_w_in * w_scale)
            target_h_in = max(0.08, bh / canvas_h * height_in * h_scale)

            align_key = str(block.get("text_align") or "left").lower()
            extra_w_in = max(0.0, target_w_in - orig_w_in)
            if align_key == "right":
                adj_left_in = max(0.0, orig_left_in - extra_w_in)
            elif align_key == "center":
                adj_left_in = max(0.0, orig_left_in - extra_w_in / 2.0)
            else:
                adj_left_in = orig_left_in

            if adj_left_in >= width_in - 0.05 or orig_top_in >= height_in - 0.05:
                continue
            target_w_in = min(target_w_in, width_in - adj_left_in)
            target_h_in = min(target_h_in, height_in - orig_top_in)

            left = Inches(adj_left_in)
            top = Inches(orig_top_in)
            width = Inches(target_w_in)
            height = Inches(target_h_in)

            box = slide.shapes.add_textbox(left, top, width, height)
            tf = box.text_frame
            tf.word_wrap = not (is_single_line and len(text) <= 24)
            tf.margin_left = 0
            tf.margin_right = 0
            tf.margin_top = 0
            tf.margin_bottom = 0
            tf.vertical_anchor = MSO_ANCHOR.TOP
            try:
                tf.auto_size = MSO_AUTO_SIZE.NONE
            except Exception:  # pragma: no cover
                pass

            weight = str(block.get("font_weight") or "400").strip().lower()
            try:
                bold = int(float(weight)) >= 600
            except ValueError:
                bold = weight in {"bold", "bolder"}

            color_val = block.get("color_rgb") or [27, 36, 50]
            try:
                r, g, b = [max(0, min(255, int(c))) for c in list(color_val)[:3]]
            except (TypeError, ValueError):
                r, g, b = 27, 36, 50

            align = PP_ALIGN.CENTER if align_key == "center" else PP_ALIGN.RIGHT if align_key == "right" else PP_ALIGN.LEFT
            line_spacing = max(0.85, min(2.0, (line_px * 0.75) / max(1.0, font_pt)))

            lines = text.split("\n")
            for idx, line in enumerate(lines):
                para = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
                para.alignment = align
                para.line_spacing = round(line_spacing, 2)
                run = para.add_run()
                run.text = line
                run.font.size = Pt(font_pt)
                run.font.bold = bold
                run.font.color.rgb = RGBColor(r, g, b)
                _set_run_font(run, font_name)

        _ensure_pictures_at_bottom(slide)

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(target))
    return target


def export_slides_to_pptx_native(
    slides_data: list[dict[str, Any]],
    output_pptx: Any,
    theme: dict[str, Any] | None = None,
) -> Any:
    """Render normalised slide dicts into a 16:9 fully native editable .pptx."""
    from pathlib import Path

    if not slides_data:
        raise ValueError("slides_data 不能为空，无法生成 PPTX")

    pages = normalize_ppt_pages(slides_data)
    prs = Presentation()
    prs.slide_width = Inches(SLIDE_WIDTH_IN)
    prs.slide_height = Inches(SLIDE_HEIGHT_IN)
    blank_layout = prs.slide_layouts[6]

    total = len(pages)
    for idx, page in enumerate(pages):
        slide = prs.slides.add_slide(blank_layout)
        slide_theme = page.get("theme") if isinstance(page.get("theme"), dict) else theme
        palette = _build_palette(slide_theme)
        _apply_canvas(slide, palette)
        layout = page.get("layout_type") or _canonical_layout(page.get("layout")) or LAYOUT_SPLIT
        renderer = _RENDERERS.get(layout, _render_split_cards_slide)
        page_label = f"{idx + 1:02d} / {total:02d}"
        renderer(slide, page, palette, page_label)

    target = Path(output_pptx)
    target.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(target))
    return target