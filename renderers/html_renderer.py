"""Jinja2 + Playwright Chromium high-DPI PNG renderer with multi-template routing."""

from __future__ import annotations

import base64
import html as html_lib
import logging
import mimetypes
import re
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.async_api import async_playwright

from core.config import settings
from core.template_audit import (
    audit_report,
    audit_template_html,
    min_font_size_for_template,
)
from renderers.font_manager import build_font_face_css

logger = logging.getLogger(__name__)


def _iter_brand_kits() -> list[dict[str, Any]]:
    """Return every saved brand kit (best-effort; never raises)."""
    try:
        from core.brand_kit import list_brand_kits

        return list_brand_kits()
    except Exception:  # pragma: no cover - audit must never break rendering
        return []


def encode_image_to_data_url(image_path: str | Path | None) -> str | None:
    """Read a local image file and convert it to a base64 data URL."""
    if not image_path:
        return None
    path = Path(image_path)
    if not path.exists() or not path.is_file():
        return None
    mime_type, _ = mimetypes.guess_type(str(path))
    if not mime_type:
        mime_type = "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def _build_highlighted_title(title: str, highlight_word: str | None) -> str:
    """Safely escape title HTML, preserve newlines, and wrap highlight_word."""
    safe_title = html_lib.escape(title or "")
    if highlight_word:
        safe_hl = html_lib.escape(highlight_word)
        if safe_hl in safe_title:
            safe_title = safe_title.replace(
                safe_hl,
                f'<span class="title-highlight">{safe_hl}</span>',
                1,
            )
    return safe_title.replace("\n", "<br>")


def _deep_fill_defaults(defaults: dict[str, Any], actual: dict[str, Any]) -> dict[str, Any]:
    """Merge actual values on top of defaults recursively without mutating inputs."""
    merged = deepcopy(defaults)
    for key, val in actual.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_fill_defaults(merged[key], val)
        elif val is not None:
            merged[key] = val
    return merged


def _resolve_template_name(
    preset: dict[str, Any],
    design_json: dict[str, Any] | None = None,
    template_override: str | None = None,
) -> str:
    """Resolve template from override -> preset.templates[style_key] -> default -> preset.template."""
    if template_override and template_override.strip():
        return template_override.strip()
    templates_map = preset.get("templates")
    if isinstance(templates_map, dict) and templates_map:
        style_key = str((design_json or {}).get("style_key") or "").strip()
        if style_key and isinstance(templates_map.get(style_key), str) and templates_map[style_key].strip():
            return templates_map[style_key].strip()
        default_tpl = templates_map.get("default")
        if isinstance(default_tpl, str) and default_tpl.strip():
            return default_tpl.strip()
    return str(preset["template"])


def _resolve_font_size(
    design_json: dict[str, Any],
    merged_design: dict[str, Any],
    key: str,
) -> int | None:
    """Resolve typography size preferring explicit top-level keys, then layout.*, then defaults."""
    raw = design_json.get(key)
    raw_layout = design_json.get("layout")
    if raw is None and isinstance(raw_layout, dict):
        raw = raw_layout.get(key)
    if raw is None:
        raw = merged_design.get(key)
    merged_layout = merged_design.get("layout")
    if raw is None and isinstance(merged_layout, dict):
        raw = merged_layout.get(key)
    if raw is None:
        return None
    try:
        return int(round(float(raw)))
    except (TypeError, ValueError):
        return None


_XHS_COMMON_DEFAULTS: dict[str, Any] = {
    "eyebrow": "2026 实用好物实测",
    "title": "普通人也能看懂的\n商业视觉排版秘籍",
    "highlight_word": "商业视觉排版",
    "subtitle": "3 个核心视觉层级原则，让点击率翻倍",
    "badges": ["高对比层级", "呼吸感留白", "确定性排版"],
    "callout_card": {
        "kicker": "核心结论",
        "body": "好封面不靠堆满文字，而是用清晰的主次关系和留白引导视线。",
        "cta": "点赞收藏",
    },
    "footer_tag": "@Design Studio · 视觉指南",
    "theme": {
        "bg_start": "#FFF8F2",
        "bg_end": "#FDECE2",
        "card_bg": "rgba(255, 255, 255, 0.86)",
        "card_border": "rgba(255, 107, 74, 0.24)",
        "text_primary": "#18181B",
        "text_secondary": "#52525B",
        "accent": "#FF4D4F",
        "accent_soft": "#FFE8E6",
        "glow_primary": "rgba(255, 107, 74, 0.28)",
        "glow_secondary": "rgba(255, 193, 7, 0.22)",
        "is_dark": False,
    },
    "layout": {
        "title_size": 76,
        "subtitle_size": 32,
        "align": "left",
    },
}


_TEMPLATE_DEFAULTS: dict[str, dict[str, Any]] = {
    "xhs_cover_01.html": deepcopy(_XHS_COMMON_DEFAULTS),
    "xhs_editorial_02.html": _deep_fill_defaults(
        _XHS_COMMON_DEFAULTS,
        {
            "eyebrow": "ISSUE NO. 14 · 深度人物与方法论",
            "title": "少即是多\n重构你的信息审美",
            "highlight_word": "信息审美",
            "subtitle": "杂志级留白与字体节奏，打造令人驻足阅读的高级感封面",
            "footer_tag": "EDITORIAL ARCHIVE · VOL.2026",
            "layout": {"title_size": 78, "subtitle_size": 30, "align": "left"},
        },
    ),
    "xhs_cyber_03.html": _deep_fill_defaults(
        _XHS_COMMON_DEFAULTS,
        {
            "eyebrow": "SYSTEM // AI WORKFLOW V4",
            "title": "用自动化引擎\n打造 24 小时工作流",
            "highlight_word": "自动化引擎",
            "subtitle": "拆解大模型与工具链的实战闭环，零代码门槛直接复用",
            "footer_tag": "@CYBER STUDIO · TECH BRIEF",
            "theme": {
                "bg_start": "#060B18",
                "bg_end": "#0D1730",
                "card_bg": "rgba(15, 23, 42, 0.72)",
                "card_border": "rgba(34, 211, 238, 0.34)",
                "text_primary": "#F8FAFC",
                "text_secondary": "#94A3B8",
                "accent": "#22D3EE",
                "accent_soft": "rgba(34, 211, 238, 0.16)",
                "glow_primary": "rgba(34, 211, 238, 0.28)",
                "glow_secondary": "rgba(168, 85, 247, 0.24)",
                "is_dark": True,
            },
            "layout": {"title_size": 78, "subtitle_size": 30, "align": "left"},
        },
    ),
    "xhs_impact_04.html": _deep_fill_defaults(
        _XHS_COMMON_DEFAULTS,
        {
            "eyebrow": "爆款实测 · 强烈建议收藏",
            "title": "别再瞎忙了\n这3步效率直接翻倍",
            "highlight_word": "直接翻倍",
            "subtitle": "90% 人踩过的低效坑，一页看懂真正省时的核心动作",
            "footer_tag": "点击立即查看完整步骤 ↗",
            "layout": {"title_size": 90, "subtitle_size": 32, "align": "left"},
        },
    ),
    "ecom_hero_01.html": {
        "brand_tag": "OFFICIAL · 旗舰甄选",
        "promo_badge": "限时直降",
        "title": "旗舰品质 · 一眼心动",
        "subtitle": "匠心工艺打造，兼顾高颜值与日常实用体验",
        "product_caption": "2026 升级版 · 顺丰极速发货",
        "selling_points": [
            {"title": "严选材质", "desc": "触感细腻耐用"},
            {"title": "人体工学", "desc": "久用依然舒适"},
            {"title": "售后无忧", "desc": "7 天无理由退换"},
        ],
        "price_bar": {
            "label": "活动到手价",
            "price": "¥199",
            "original_price": "日常价 ¥299",
            "cta": "下单立享好礼",
        },
        "theme": {
            "bg_start": "#F7F4EF",
            "bg_end": "#EAE3D7",
            "stage_bg": "rgba(255, 255, 255, 0.72)",
            "card_bg": "rgba(255, 255, 255, 0.90)",
            "text_primary": "#1C1917",
            "text_secondary": "#57534E",
            "accent": "#C2410C",
            "accent_text": "#FFFFFF",
            "bar_bg": "#1C1917",
            "bar_text": "#FAFAF9",
            "glow_primary": "rgba(194, 65, 12, 0.18)",
            "is_dark": False,
        },
        "layout": {"title_size": 78, "subtitle_size": 32},
    },
    "ecom_detail_01.html": {
        "eyebrow": "CORE PERFORMANCE · 核心卖点解析",
        "spec_highlight": "PRO GRADE · 实验室实测",
        "title": "三重精工结构\n重新定义耐用标准",
        "subtitle": "从核心用料到细节握持，每一处参数都经得起长期高频使用",
        "spec_cards": [
            {"metric": "316L", "title": "医用级内胆", "desc": "耐腐蚀无异味，饮用更安心"},
            {"metric": "24H", "title": "长效锁温层", "desc": "真空镀铜隔热，冷热皆持久"},
            {"metric": "185g", "title": "轻量化机身", "desc": "随身通勤无负担，单手可握"},
        ],
        "trust_badges": ["SGS 材质安全认证", "1 年只换不修质保", "顺丰官方包邮直发"],
        "theme": {
            "bg_start": "#F5F7FA",
            "bg_end": "#E6ECF2",
            "card_bg": "rgba(255, 255, 255, 0.92)",
            "text_primary": "#0F172A",
            "text_secondary": "#475569",
            "accent": "#1D4ED8",
            "accent_soft": "#DBEAFE",
            "is_dark": False,
        },
        "layout": {"title_size": 72, "subtitle_size": 30},
    },
    "promo_poster_01.html": {
        "eyebrow": "2026 年度会员超级盛典",
        "urgency_badge": "限时 72 小时",
        "title": "年度全系特惠\n错过再等一年",
        "subtitle": "全年最低核爆补贴 · 满减叠加官方立减，到手直接省一半",
        "offer_anchor": {
            "label": "盛典巅峰到手价",
            "main_value": "¥299",
            "unit": "起",
            "original_value": "官方日常价 ¥599",
            "sub_note": "前 500 名下单额外加赠价值 ¥129 定制礼盒",
        },
        "benefits": [
            {"tag": "权益 01", "title": "直降立减", "desc": "官方补贴 50% 无需凑单"},
            {"tag": "权益 02", "title": "买一赠二", "desc": "核心配件礼盒随单发出"},
            {"tag": "权益 03", "title": "价保全年", "desc": "买贵双倍退差，售后无忧"},
        ],
        "deadline": "活动截止：2026 年 12 月 31 日 23:59",
        "cta_text": "立即锁定优惠席位 →",
        "footer_note": "官方旗舰店活动专享 · 最终解释权归品牌所有",
        "theme": {
            "bg_start": "#24080C",
            "bg_end": "#0F0608",
            "card_bg": "rgba(255, 255, 255, 0.08)",
            "text_primary": "#FFF7ED",
            "text_secondary": "#FED7AA",
            "accent": "#F59E0B",
            "accent_text": "#1C1917",
            "is_dark": True,
        },
        "layout": {"title_size": 86, "subtitle_size": 32},
    },
    "info_card_01.html": {
        "eyebrow": "知识清单 · BRIEFING CARD",
        "page_badge": "01 / 精华卡片",
        "title": "高效能人士都在用的\n5 条 AI 协作心法",
        "subtitle": "告别碎片化试错，建立可复制的个人智能工作流",
        "points": [
            {"tag": "定目标", "title": "先给约束再要结果", "desc": "明确受众、篇幅、禁忌与输出格式，准确率立涨 3 倍"},
            {"tag": "建模板", "title": "把高频指令沉淀为 Preset", "desc": "固定结构与配色 Token，避免每次从零写提示词"},
            {"tag": "做拆解", "title": "策划与渲染彻底解耦", "desc": "大模型专注语义结构，代码引擎负责像素级排版"},
            {"tag": "设质检", "title": "先审图再交付", "desc": "自动排查文字溢出与对比度问题，减少人工返工"},
        ],
        "summary_box": {
            "label": "今日金句总结",
            "quote": "真正拉开差距的不是工具本身，而是你把经验固化成流水线的能力。",
        },
        "footer_tag": "@效率方法论 · 建议点赞收藏反复看",
        "theme": {
            "bg_start": "#F2F6F4",
            "bg_end": "#E4ECE8",
            "card_bg": "#FFFFFF",
            "text_primary": "#14261E",
            "text_secondary": "#476055",
            "accent": "#0F766E",
            "accent_soft": "#CCFBF1",
            "is_dark": False,
        },
        "layout": {"title_size": 66, "subtitle_size": 28},
    },
    "ppt_slide_01.html": {
        "section_index": "01 / EXECUTIVE SUMMARY",
        "eyebrow": "商业汇报观点页",
        "title": "以确定性设计流水线\n重塑视觉内容生产力",
        "subtitle": "结合大模型结构化策划与高保真浏览器渲染，实现全链路提效。",
        "bullet_points": [
            {"heading": "配置驱动扩展", "detail": "垂直场景抽象为 YAML 预设，无需修改核心代码"},
            {"heading": "文字锐利可控", "detail": "HTML/CSS 确定性排版，彻底告别生图乱码问题"},
            {"heading": "视觉质检闭环", "detail": "渲染后自动审图修正，保证商用交付稳定性"},
        ],
        "key_metrics": [
            {"value": "10x", "label": "出图效率提升", "note": "秒级批量交付"},
            {"value": "100%", "label": "文字零错字率", "note": "浏览器矢量排版"},
            {"value": "2x", "label": "高清视网膜输出", "note": "PNG 无损导出"},
        ],
        "presenter": "Design Studio Engine · 商业汇报专版",
        "theme": {
            "bg_start": "#0B1220",
            "bg_end": "#111C33",
            "card_bg": "rgba(255, 255, 255, 0.06)",
            "card_border": "rgba(148, 163, 184, 0.22)",
            "text_primary": "#F8FAFC",
            "text_secondary": "#94A3B8",
            "accent": "#38BDF8",
            "accent_soft": "rgba(56, 189, 248, 0.16)",
            "glow_primary": "rgba(56, 189, 248, 0.24)",
            "glow_secondary": "rgba(99, 102, 241, 0.20)",
            "is_dark": True,
        },
        "layout": {"title_size": 68, "subtitle_size": 28},
    },
    "ppt_data_02.html": {
        "section_index": "02 / DATA INSIGHTS",
        "eyebrow": "核心指标与业务增长复盘",
        "title": "核心转化效率跃升 3.2 倍\n全渠道获客成本显著下降",
        "subtitle": "基于 2026 Q4 实测样本统计，自动化视觉生产体系在点击率与交付人效上全面领跑。",
        "key_metrics": [
            {"value": "+186", "unit": "%", "label": "封面平均点击率增幅", "note": "较传统人工排版同比提升"},
            {"value": "3.2", "unit": "x", "label": "单日视觉产出人效", "note": "端到端耗时压缩至 40 秒内"},
            {"value": "99.4", "unit": "%", "label": "一次交付质检通过率", "note": "文字零错字且无溢出裁切"},
        ],
        "conclusion": "核心结论：建议在 Q1 将自媒体封面与电商详情模块全面迁入确定性渲染中台，释放 70% 重复设计人力。",
        "bullet_points": [],
        "presenter": "商业数据洞察中心 · 2026 Q4 季度汇报",
        "theme": {
            "bg_start": "#09111E",
            "bg_end": "#101E36",
            "card_bg": "rgba(255, 255, 255, 0.05)",
            "card_border": "rgba(56, 189, 248, 0.24)",
            "text_primary": "#F8FAFC",
            "text_secondary": "#94A3B8",
            "accent": "#38BDF8",
            "accent_soft": "rgba(56, 189, 248, 0.16)",
            "glow_primary": "rgba(56, 189, 248, 0.22)",
            "glow_secondary": "rgba(16, 185, 129, 0.18)",
            "is_dark": True,
        },
        "layout": {"title_size": 64, "subtitle_size": 26},
    },
    "carousel_page_01.html": {
        "eyebrow": "系列干货 · CAROUSEL SUITE",
        "page_indicator": "01 / 04",
        "page_layout": "points",
        "title": "系统化拆解核心方法论",
        "subtitle": "结构清晰、一页一个重点，直接适配小红书与公众号长图阅读。",
        "tags": ["干货清单", "结构拆解", "建议收藏"],
        "teaser_label": "本篇导览",
        "teaser": "用 4 页精炼内容带你掌握底层原则、实操动作与高频避坑点。",
        "points": [
            {"title": "先定框架再填细节", "desc": "明确核心问题与受众痛点，保持通篇逻辑一致。"},
            {"title": "一页只讲一个核心结论", "desc": "控制单页文字密度，用强视觉层级抓住读者注意力。"},
            {"title": "附带可直接落地的步骤", "desc": "用具体动作替代空泛鸡汤，提高收藏与转发率。"},
        ],
        "summary_label": "本篇核心金句",
        "summary_quote": "把经验沉淀为标准化清单，才能实现高质量内容稳定输出。",
        "footer_tag": "@效率方法论 · 干货合集",
        "cta": "左滑继续 →",
        "theme": {
            "bg_start": "#FFF9F4",
            "bg_end": "#FBEFE6",
            "card_bg": "#FFFFFF",
            "card_border": "rgba(234, 88, 12, 0.22)",
            "text_primary": "#1C1917",
            "text_secondary": "#57534E",
            "accent": "#EA580C",
            "accent_soft": "#FFEDD5",
            "glow_primary": "rgba(234, 88, 12, 0.20)",
            "is_dark": False,
        },
        "layout": {"title_size": 66, "subtitle_size": 28},
    },
}


def _inject_attached_images(html_code: str, attached_files: list[str] | None) -> str:
    """Replace {{ATTACHED_IMAGE_N}} placeholders with base64 data URLs."""
    if not html_code or not attached_files:
        return html_code
    processed = html_code
    for idx, raw_path in enumerate(attached_files):
        if not raw_path:
            continue
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = (settings.base_dir / candidate).resolve()
        data_url = encode_image_to_data_url(candidate)
        if not data_url:
            continue
        pattern = re.compile(r"\{\{\s*ATTACHED_IMAGE_" + str(idx) + r"\s*\}\}")
        processed = pattern.sub(lambda _: data_url, processed)
    return processed


def _strip_heavy_svg_filters(html_content: str) -> str:
    """Remove expensive SVG <filter> blocks that can crash headless Skia at 2x DPI."""
    cleaned = re.sub(r"<filter\b[\s\S]*?</filter>", "", html_content, flags=re.IGNORECASE)
    cleaned = re.sub(r"filter\s*:\s*url\([^)]+\)\s*;?", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\sfilter=["\']url\([^)]+\)["\']', "", cleaned, flags=re.IGNORECASE)
    return cleaned


def _strip_expensive_effects(html_content: str) -> str:
    """Strip CSS effects known to crash Chromium/Skia (backdrop blur, blend modes, big blurs)."""
    cleaned = _strip_heavy_svg_filters(html_content)
    cleaned = re.sub(r"(?:-webkit-)?backdrop-filter\s*:\s*[^;}\"']+;?", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"mix-blend-mode\s*:\s*[^;}\"']+;?", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"will-change\s*:\s*[^;}\"']+;?", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"filter\s*:\s*(?:blur|drop-shadow|brightness|contrast|saturate)\([^)]*\)\s*;?", "", cleaned, flags=re.IGNORECASE)
    return cleaned


def _strip_box_shadows(html_content: str) -> str:
    """Deepest fallback: drop box shadows, the last common cause of Skia raster crashes."""
    return re.sub(r"box-shadow\s*:\s*[^;}\"']+;?", "", html_content, flags=re.IGNORECASE)


def resolve_media_assets_in_html(
    html_code: str,
    media_assets: dict[str, str] | None,
) -> str:
    """Resolve {{MEDIA_slot}} placeholders and normalize local asset file:/// URIs."""
    if not html_code or not media_assets:
        return html_code
    processed = html_code
    for slot_id, raw_target in media_assets.items():
        if not raw_target:
            continue
        target_str = str(raw_target).strip()
        if target_str.startswith(("data:", "file://")):
            canonical_uri = target_str
            parsed = urlparse(target_str) if target_str.startswith("file://") else None
            decoded_path = unquote(parsed.path).lstrip("/") if parsed else ""
            # Handle Windows path inside file:///D:/... vs POSIX
            if decoded_path and len(decoded_path) >= 2 and decoded_path[1] == ":":
                local_path = Path(decoded_path)
            elif parsed:
                local_path = Path(unquote(parsed.path))
            else:
                local_path = None
        else:
            local_path = Path(target_str)
            if not local_path.is_absolute():
                local_path = (settings.base_dir / local_path).resolve()
            else:
                local_path = local_path.resolve()
            canonical_uri = local_path.as_uri()

        for placeholder in (
            r"\{\{\s*MEDIA_" + re.escape(slot_id) + r"\s*\}\}",
            r"\{\{\s*" + re.escape(slot_id) + r"\s*\}\}",
        ):
            processed = re.sub(placeholder, lambda _m, u=canonical_uri: u, processed)

        if local_path is not None:
            decoded_prefix = f"file:///{str(local_path).replace(chr(92), '/')}"
            match_candidates = {
                str(local_path),
                str(local_path).replace("\\", "/"),
                decoded_prefix,
                f"outputs/assets/{local_path.name}",
                f"outputs\\assets\\{local_path.name}",
                local_path.name,
            }

            def _normalize_src(match: re.Match[str]) -> str:
                quote, cur = match.group(1), match.group(2).strip()
                if cur == canonical_uri:
                    return match.group(0)
                if cur in match_candidates or unquote(cur) in match_candidates:
                    return f"src={quote}{canonical_uri}{quote}"
                return match.group(0)

            processed = re.sub(
                r'src\s*=\s*(["\'])([^"\']+)\1',
                _normalize_src,
                processed,
                flags=re.IGNORECASE,
            )
    return processed


_ECHARTS_JS_PATH: Path = (settings.base_dir / "assets" / "js" / "echarts.min.js").resolve()

_ECHARTS_INIT_SCRIPT = """
<script id="local-echarts-init">
(function () {
  function parseOption(raw) {
    if (!raw) return null;
    var text = String(raw).trim();
    try { return JSON.parse(text); } catch (e1) {}
    try {
      var fixed = text
        .replace(/&quot;/g, '"')
        .replace(/&#39;/g, "'")
        .replace(/&amp;/g, '&')
        .replace(/,\\s*([}\\]])/g, '$1');
      return JSON.parse(fixed);
    } catch (e2) {}
    try { return (new Function('return (' + text + ')'))(); } catch (e3) { return null; }
  }
  function disableAnim(opt) {
    if (!opt || typeof opt !== 'object') return opt;
    opt.animation = false;
    opt.animationDuration = 0;
    opt.animationDurationUpdate = 0;
    if (Array.isArray(opt.series)) {
      for (var i = 0; i < opt.series.length; i++) {
        if (opt.series[i] && typeof opt.series[i] === 'object') {
          opt.series[i].animation = false;
          opt.series[i].animationDuration = 0;
        }
      }
    }
    return opt;
  }
  function initAll() {
    if (typeof window.echarts === 'undefined') {
      return { total: 0, rendered: 0, errors: ['echarts missing'] };
    }
    var nodes = document.querySelectorAll('[data-echarts-option]');
    var rendered = 0;
    var errors = [];
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i];
      if (el.getAttribute('data-echarts-ready') === '1') { rendered++; continue; }
      var opt = parseOption(el.getAttribute('data-echarts-option'));
      if (!opt || typeof opt !== 'object') {
        errors.push('Invalid option at index ' + i);
        continue;
      }
      disableAnim(opt);
      if (!el.clientHeight || el.clientHeight < 20) el.style.minHeight = '280px';
      if (!el.clientWidth || el.clientWidth < 20) el.style.width = '100%';
      try {
        var inst = window.echarts.getInstanceByDom(el) || window.echarts.init(el, null, { renderer: 'svg' });
        inst.setOption(opt, true);
        el.setAttribute('data-echarts-ready', '1');
        rendered++;
      } catch (err) {
        errors.push(String(err));
      }
    }
    window.__ECHARTS_STATUS__ = { total: nodes.length, rendered: rendered, errors: errors };
    return window.__ECHARTS_STATUS__;
  }
  window.__initLocalECharts = initAll;
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initAll);
  } else {
    initAll();
  }
})();
</script>
""".strip()


def _inject_echarts_support(html_content: str) -> str:
    """Inject local echarts.min.js + offline SVG init script when data-echarts-option is present."""
    if not html_content or "data-echarts-option" not in html_content:
        return html_content
    if 'id="local-echarts-lib"' in html_content:
        return html_content
    echarts_file = _ECHARTS_JS_PATH
    if not echarts_file.exists():
        return html_content

    lib_tag = f'<script id="local-echarts-lib" src="{echarts_file.as_uri()}"></script>'
    snippet = f"\n{lib_tag}\n{_ECHARTS_INIT_SCRIPT}\n"

    lower = html_content.lower()
    body_close = lower.rfind("</body>")
    if body_close != -1:
        return html_content[:body_close] + snippet + html_content[body_close:]
    return html_content + snippet


def _inject_local_fonts(html_content: str) -> str:
    """Inject local @font-face CSS into <head> so Chinese fonts load 100% offline."""
    if not html_content:
        return html_content
    css = build_font_face_css()
    if not css:
        return html_content
    if 'id="local-commercial-fonts"' in html_content:
        return html_content
    lower = html_content.lower()
    head_close = lower.rfind("</head>")
    if head_close != -1:
        return html_content[:head_close] + css + "\n" + html_content[head_close:]
    head_open = lower.find("<head")
    if head_open != -1:
        tag_end = html_content.find(">", head_open)
        if tag_end != -1:
            return html_content[: tag_end + 1] + "\n" + css + html_content[tag_end + 1 :]
    html_open = lower.find("<html")
    if html_open != -1:
        tag_end = html_content.find(">", html_open)
        if tag_end != -1:
            return (
                html_content[: tag_end + 1]
                + "\n<head>"
                + css
                + "</head>\n"
                + html_content[tag_end + 1 :]
            )
    return css + "\n" + html_content


_CHROMIUM_ARGS = [
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--renderer-process-limit=1",
    "--disable-extensions",
    "--disable-background-networking",
    "--allow-file-access-from-files",
]


async def _launch_chromium(p: Any, channel: str | None = None) -> Any:
    """Launch headless Chromium; optionally the full browser build for heavy CSS."""
    kwargs: dict[str, Any] = {"headless": True, "args": list(_CHROMIUM_ARGS)}
    if channel:
        kwargs["channel"] = channel
    return await p.chromium.launch(**kwargs)


async def _load_html_with_local_fonts(page: Any, content: str, work_dir: Path) -> None:
    """Load HTML from a file:// URL so Chromium can read local @font-face files.

    ``page.set_content`` gives the page an opaque about:blank origin, which Chromium
    blocks from loading ``file:///`` font sources even with file access enabled. Writing
    a temporary HTML file and navigating to its file:// URL keeps 100% offline font
    loading without embedding tens of MB of base64 into every render.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    tmp_html = (work_dir / f"._render_{uuid.uuid4().hex}.html").resolve()
    tmp_html.write_text(content, encoding="utf-8")
    try:
        await page.goto(tmp_html.as_uri(), wait_until="load")
    finally:
        tmp_html.unlink(missing_ok=True)


def _prepare_html_for_browser(
    html_content: str,
    attached_files: list[str] | None = None,
    media_assets: dict[str, str] | None = None,
) -> str:
    """Resolve media placeholders/URIs and inject offline fonts + ECharts support."""
    processed = _inject_attached_images(html_content, attached_files)
    processed = resolve_media_assets_in_html(processed, media_assets)
    processed = _inject_local_fonts(processed)
    return _inject_echarts_support(processed)


async def _wait_page_ready(page: Any, content: str) -> None:
    """Ensure local fonts, decoded <img> assets, and offline ECharts SVGs are settled."""
    await page.evaluate("() => document.fonts.ready")
    await page.evaluate(
        """() => Promise.all(Array.from(document.images).map((img) => {
            if (img.complete) return Promise.resolve();
            return new Promise((resolve) => { img.onload = resolve; img.onerror = resolve; });
        }))"""
    )
    if "data-echarts-option" in content:
        await page.evaluate("() => window.__initLocalECharts && window.__initLocalECharts()")
        await page.wait_for_timeout(50)


async def _screenshot_html_to_png(
    html_content: str,
    width: int,
    height: int,
    scale: int,
    output_path: str | Path,
) -> Path:
    """Launch headless Chromium, load HTML content, and export PNG screenshot."""
    target = Path(output_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    html_content = _prepare_html_for_browser(html_content)
    stripped_html = _strip_expensive_effects(html_content)
    deep_html = _strip_box_shadows(stripped_html)
    attempts: list[tuple[str, int, str | None]] = [(html_content, scale, None)]
    if stripped_html != html_content:
        attempts.append((stripped_html, scale, None))
    if scale > 1:
        attempts.append((stripped_html, 1, None))
    if deep_html != stripped_html:
        attempts.append((deep_html, 1, None))
    attempts.append((stripped_html, 1, "chromium"))

    last_exc: Exception | None = None
    for idx, (content, cur_scale, channel) in enumerate(attempts):
        try:
            async with async_playwright() as p:
                browser = await _launch_chromium(p, channel)
                try:
                    context = await browser.new_context(
                        viewport={"width": width, "height": height},
                        device_scale_factor=cur_scale,
                    )
                    page = await context.new_page()
                    await _load_html_with_local_fonts(page, content, target.parent)
                    await _wait_page_ready(page, content)
                    await page.screenshot(
                        path=str(target),
                        type="png",
                        full_page=False,
                    )
                    await context.close()
                finally:
                    await browser.close()
            return target
        except Exception as exc:
            last_exc = exc
            if idx < len(attempts) - 1:
                continue
            raise

    assert last_exc is not None
    raise last_exc


async def render_raw_html_to_png(
    html_code: str,
    canvas: dict[str, Any],
    output_path: str | Path,
    attached_files: list[str] | None = None,
    media_assets: dict[str, str] | None = None,
) -> Path:
    """Render an AI-generated standalone HTML document directly to a high-DPI PNG."""
    width = int((canvas or {}).get("width", 900))
    height = int((canvas or {}).get("height", 1200))
    scale = int((canvas or {}).get("scale", 2))
    processed_html = _inject_attached_images(html_code, attached_files)
    processed_html = resolve_media_assets_in_html(processed_html, media_assets)
    return await _screenshot_html_to_png(
        html_content=processed_html,
        width=width,
        height=height,
        scale=scale,
        output_path=output_path,
    )


_HYBRID_TEXT_EXTRACT_JS = r"""
() => {
  const OUT = [];
  const CAPTURED = [];
  const SVG_TAGS = new Set(['svg','path','g','rect','circle','text','tspan','line','polygon','polyline','ellipse','defs','use','foreignobject','mask','clippath','pattern','linearGradient']);
  const SKIP_TAGS = new Set(['SCRIPT','STYLE','NOSCRIPT','TEMPLATE','HEAD','META','LINK','TITLE','BR','HR','IMG','VIDEO','AUDIO','CANVAS','IFRAME','INPUT','TEXTAREA','SELECT','OPTION','svg']);

  const parseColor = (st) => {
    const pick = (s) => {
      const m = String(s || '').match(/rgba?\(([^)]+)\)/);
      if (!m) return null;
      const p = m[1].split(',').map((v) => parseFloat(v));
      const a = p.length >= 4 && !Number.isNaN(p[3]) ? p[3] : 1;
      if (a <= 0.02) return null;
      return [Math.round(p[0] || 0), Math.round(p[1] || 0), Math.round(p[2] || 0)];
    };
    const fill = pick(st.webkitTextFillColor);
    if (fill) return fill;
    const c = pick(st.color);
    if (c) return c;
    const bgMatch = String(st.backgroundImage || '').match(/rgba?\([^)]+\)/);
    const bgc = bgMatch ? pick(bgMatch[0]) : null;
    return bgc;
  };
  const alignOf = (s) => {
    const v = String(s || '').toLowerCase();
    if (v === 'center') return 'center';
    if (v === 'right' || v === 'end') return 'right';
    if (v === 'justify') return 'justify';
    return 'left';
  };
  const visible = (el) => {
    for (let cur = el; cur && cur.nodeType === 1; cur = cur.parentElement) {
      const st = getComputedStyle(cur);
      if (st.display === 'none' || st.visibility === 'hidden' || st.visibility === 'collapse') return false;
      if (parseFloat(st.opacity || '1') <= 0.02) return false;
      if (st.clipPath === 'inset(50%)') return false;
    }
    const selfSt = getComputedStyle(el);
    if (!parseColor(selfSt)) return false;
    return true;
  };
  const isInline = (el) => {
    const d = getComputedStyle(el).display;
    return d === 'inline' || d === 'inline-block' || d === 'inline-flex' || d === 'contents' || d === 'ruby';
  };
  const gather = (el) => {
    let out = '';
    for (const n of el.childNodes) {
      if (n.nodeType === 3) { out += n.textContent; continue; }
      if (n.nodeType !== 1) continue;
      const tag = n.tagName.toUpperCase();
      if (tag === 'BR') { out += '\n'; continue; }
      if (SKIP_TAGS.has(tag) || SVG_TAGS.has(n.tagName.toLowerCase())) continue;
      if (isInline(n)) out += gather(n);
    }
    return out;
  };
  const clean = (text) => String(text || '')
    .replace(/[\t\u00a0]+/g, ' ')
    .split('\n')
    .map((line) => line.replace(/ +/g, ' ').trim())
    .filter((line) => line.length > 0)
    .join('\n')
    .trim();

  const walk = (el) => {
    if (!el || el.nodeType !== 1) return;
    const tag = el.tagName.toUpperCase();
    if (SKIP_TAGS.has(tag)) return;
    if (el.closest && el.closest('svg')) return;
    if (el.hasAttribute && el.hasAttribute('data-echarts-option')) return;
    if (el.closest && el.closest('[data-echarts-option]')) return;
    if (el.getAttribute && el.getAttribute('data-ppt-bg') === 'true') return;
    if (el.getAttribute && el.getAttribute('data-ppt-skip') === 'true') return;
    if (!visible(el)) return;

    const childEls = Array.from(el.children).filter((c) => c.tagName !== 'BR');
    const hasDirectText = Array.from(el.childNodes).some((n) => n.nodeType === 3 && n.textContent.trim().length > 0);
    const allInline = childEls.length > 0 && childEls.every((c) => isInline(c));
    const isRoot = tag === 'HTML' || tag === 'BODY';

    if (!isRoot && (hasDirectText || allInline)) {
      const text = clean(gather(el));
      if (text) {
        let box = el.getBoundingClientRect();
        try {
          const range = document.createRange();
          range.selectNodeContents(el);
          const rects = Array.from(range.getClientRects()).filter((r) => r.width > 0 || r.height > 0);
          if (rects.length) {
            let x1 = 1e9, y1 = 1e9, x2 = -1e9, y2 = -1e9;
            for (const r of rects) {
              x1 = Math.min(x1, r.left); y1 = Math.min(y1, r.top);
              x2 = Math.max(x2, r.right); y2 = Math.max(y2, r.bottom);
            }
            if (x2 > x1 && y2 > y1) {
              box = { left: x1, top: y1, right: x2, bottom: y2, width: x2 - x1, height: y2 - y1 };
            }
          }
        } catch (e) { /* keep element rect */ }

        if (box.width > 1 && box.height > 1) {
          const st = getComputedStyle(el);
          const fs = parseFloat(st.fontSize) || 16;
          const lh = st.lineHeight === 'normal' ? fs * 1.4 : (parseFloat(st.lineHeight) || fs * 1.4);
          OUT.push({
            text: text,
            x: box.left, y: box.top, w: box.width, h: box.height,
            font_size_px: fs,
            font_weight: String(st.fontWeight || '400'),
            color_rgb: parseColor(st) || [27, 36, 50],
            text_align: alignOf(st.textAlign),
            line_height_px: lh,
            font_family: String(st.fontFamily || ''),
            tag: el.tagName.toLowerCase(),
          });
          CAPTURED.push(el);
          return;
        }
      }
    }
    for (const child of Array.from(el.children)) walk(child);
  };

  walk(document.body);
  for (const el of CAPTURED) {
    try { el.style.visibility = 'hidden'; } catch (e) { /* ignore */ }
  }
  return OUT;
}
"""


async def render_hybrid_ppt_slide(
    html_content: str,
    preview_png_path: Path,
    bg_png_path: Path,
    width: int = 1280,
    height: int = 720,
    scale: int = 2,
    attached_files: list[str] | None = None,
    media_assets: dict[str, str] | None = None,
) -> list[dict]:
    """Render one 16:9 slide twice: full preview + text-free background, plus text metadata.

    1 CSS px equals 0.75 pt at 1280×720 ↔ 13.333×7.5 in, so the extracted coordinates
    map losslessly onto the PPTX canvas at 1:1 pixel fidelity.
    """
    preview_target = Path(preview_png_path).resolve()
    bg_target = Path(bg_png_path).resolve()
    preview_target.parent.mkdir(parents=True, exist_ok=True)
    bg_target.parent.mkdir(parents=True, exist_ok=True)

    html_content = _prepare_html_for_browser(
        html_content,
        attached_files=attached_files,
        media_assets=media_assets,
    )
    stripped_html = _strip_expensive_effects(html_content)
    deep_html = _strip_box_shadows(stripped_html)
    attempts: list[tuple[str, int, str | None]] = [(html_content, scale, None)]
    if stripped_html != html_content:
        attempts.append((stripped_html, scale, None))
    if scale > 1:
        attempts.append((stripped_html, 1, None))
    if deep_html != stripped_html:
        attempts.append((deep_html, 1, None))
    attempts.append((stripped_html, 1, "chromium"))

    last_exc: Exception | None = None
    for idx, (content, cur_scale, channel) in enumerate(attempts):
        try:
            async with async_playwright() as p:
                browser = await _launch_chromium(p, channel)
                try:
                    context = await browser.new_context(
                        viewport={"width": width, "height": height},
                        device_scale_factor=cur_scale,
                    )
                    page = await context.new_page()
                    await _load_html_with_local_fonts(page, content, preview_target.parent)
                    await _wait_page_ready(page, content)
                    await page.wait_for_timeout(60)

                    clip = {"x": 0, "y": 0, "width": width, "height": height}
                    await page.screenshot(path=str(preview_target), type="png", clip=clip)
                    text_blocks = await page.evaluate(_HYBRID_TEXT_EXTRACT_JS)
                    await page.wait_for_timeout(40)
                    await page.screenshot(path=str(bg_target), type="png", clip=clip)

                    await context.close()
                finally:
                    await browser.close()
            return list(text_blocks or [])
        except Exception as exc:
            last_exc = exc
            if idx < len(attempts) - 1:
                continue
            raise

    assert last_exc is not None
    raise last_exc


class HTMLRenderer:
    """Renders structured Design JSON into crisp 2x PNG images via Playwright Chromium."""

    def __init__(self, templates_dir: Path | None = None) -> None:
        self.templates_dir = (templates_dir or settings.templates_dir).resolve()
        self.jinja_env = Environment(
            loader=FileSystemLoader(str(self.templates_dir)),
            autoescape=select_autoescape(["html", "xml"]),
        )

    def render_html(
        self,
        preset: dict[str, Any],
        design_json: dict[str, Any],
        background_image_path: str | Path | None = None,
        product_image_path: str | Path | None = None,
        template_override: str | None = None,
    ) -> str:
        """Render the resolved Jinja2 HTML template with merged defaults and asset URLs."""
        raw_design = design_json or {}
        template_name = _resolve_template_name(preset, raw_design, template_override=template_override)
        defaults = _TEMPLATE_DEFAULTS.get(template_name, {})
        merged_design = _deep_fill_defaults(defaults, raw_design)

        canvas = preset.get("canvas") or {"width": 900, "height": 1200}
        theme = merged_design.get("theme", {})
        raw_layout = merged_design.get("layout")
        layout = raw_layout if isinstance(raw_layout, dict) else dict(defaults.get("layout", {}))
        title_size = _resolve_font_size(raw_design, merged_design, "title_size")
        subtitle_size = _resolve_font_size(raw_design, merged_design, "subtitle_size")

        bg_data_url = encode_image_to_data_url(background_image_path)
        product_data_url = encode_image_to_data_url(product_image_path)

        highlighted_title_html = _build_highlighted_title(
            str(merged_design.get("title", "")),
            merged_design.get("highlight_word"),
        )

        template = self.jinja_env.get_template(template_name)
        rendered = template.render(
            canvas=canvas,
            design=merged_design,
            theme=theme,
            layout=layout,
            title_size=title_size,
            subtitle_size=subtitle_size,
            highlighted_title_html=highlighted_title_html,
            background_image_data_url=bg_data_url,
            product_image_data_url=product_data_url,
        )
        return self._audit_rendered_html(rendered, merged_design, template_name)

    def _audit_rendered_html(
        self,
        rendered: str,
        design_json: dict[str, Any],
        template_name: str = "",
    ) -> str:
        """Run the deterministic template audit over freshly rendered HTML.

        Template tracks (``engine: html``) never pass through the LLM, so the
        visual-noise rules cannot police their static copy and font sizes.
        This hook strips hard-coded decorative English labels and lifts
        sub-floor font sizes while leaving brand signatures and brief-supplied
        copy untouched.
        """
        signatures: list[str] = []
        footer_signature = str(design_json.get("footer_signature") or "").strip()
        if footer_signature:
            signatures.append(footer_signature)
        for kit in _iter_brand_kits():
            sig = str(kit.get("footer_signature") or "").strip()
            if sig:
                signatures.append(sig)

        try:
            cleaned, findings = audit_template_html(
                rendered,
                design_json=design_json,
                brand_signatures=signatures,
                min_font_size=min_font_size_for_template(template_name),
            )
        except Exception as exc:  # pragma: no cover - audit must never break rendering
            logger.warning("模板静态审计异常，已跳过：%s", exc)
            return rendered
        if findings:
            logger.info("%s", audit_report(findings))
        return cleaned

    async def render_to_png(
        self,
        preset: dict[str, Any],
        design_json: dict[str, Any],
        output_path: str | Path,
        background_image_path: str | Path | None = None,
        product_image_path: str | Path | None = None,
        template_override: str | None = None,
    ) -> Path:
        """Render Design JSON through HTML/CSS and export a 2x Retina PNG screenshot."""
        canvas = preset.get("canvas") or {"width": 900, "height": 1200}
        width = int(canvas.get("width", 900))
        height = int(canvas.get("height", 1200))
        scale = int(canvas.get("scale", 2))

        html_content = self.render_html(
            preset=preset,
            design_json=design_json,
            background_image_path=background_image_path,
            product_image_path=product_image_path,
            template_override=template_override,
        )

        return await _screenshot_html_to_png(
            html_content=html_content,
            width=width,
            height=height,
            scale=scale,
            output_path=output_path,
        )
