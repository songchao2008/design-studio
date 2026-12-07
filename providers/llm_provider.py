"""LLM provider adapter with JSON cleaning, 1x retry, and smart Chinese mock fallback."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from openai import APIConnectionError, AsyncOpenAI

from core.config import settings
from renderers.font_manager import get_font_prompt_catalog

logger = logging.getLogger(__name__)


def apply_html_patches(current_html: str, patches: list[dict[str, Any]]) -> tuple[str, int, int]:
    """Apply surgical {old, new} snippet replacements to current_html without touching unrelated lines.

    Returns:
        (updated_html, applied_count, failed_count)
    """
    html = (current_html or "").replace("\r\n", "\n")
    applied_count = 0
    failed_count = 0

    for item in patches or []:
        if not isinstance(item, dict):
            failed_count += 1
            continue
        old_raw = str(item.get("old") or "").replace("\r\n", "\n")
        new_raw = str(item.get("new") or "").replace("\r\n", "\n")
        if not old_raw.strip():
            failed_count += 1
            continue

        if old_raw in html:
            html = html.replace(old_raw, new_raw, 1)
            applied_count += 1
            continue

        old_stripped = old_raw.strip()
        if old_stripped in html:
            html = html.replace(old_stripped, new_raw.strip(), 1)
            applied_count += 1
            continue

        # Fallback: match line-by-line after stripping leading/trailing whitespace
        old_lines = [ln.strip() for ln in old_stripped.splitlines() if ln.strip()]
        if old_lines:
            pattern = r"\s*".join(re.escape(ln) for ln in old_lines)
            match = re.search(pattern, html)
            if match:
                html = html[: match.start()] + new_raw.strip() + html[match.end() :]
                applied_count += 1
                continue

        failed_count += 1

    return html, applied_count, failed_count


def _is_full_rewrite_request(fix_instructions: str) -> bool:
    text = (fix_instructions or "").strip()
    rewrite_keywords = ("彻底推翻", "推翻重做", "完全重做", "重新设计整页", "更换整套风格", "换整套配色体系")
    return any(kw in text for kw in rewrite_keywords)


_SURGICAL_PATCH_PROTOCOL = (
    "\n\n【精准局部补丁协议（Surgical Patch Mode · 必须严格遵守）】\n"
    "这是一次基于已有 HTML 的【局部修改 / 视觉微调】请求。为了 100% 防止未修改区域的 SVG 图形、页眉页脚和排版发生漂移（改 A 坏 B）：\n"
    "1. **严禁重写整份 HTML**！请只定位需要修改的具体 CSS 规则或 HTML 节点，输出严格合法的 JSON 对象：\n"
    '{\n'
    '  "mode": "patch",\n'
    '  "patches": [\n'
    '    {\n'
    '      "old": "原 HTML 中需要被替换的精确代码片段（逐字符复制原代码，包含 1~3 行上下文确保唯一匹配）",\n'
    '      "new": "替换后的新代码片段"\n'
    '    }\n'
    '  ]\n'
    '}\n'
    "2. 只有当指令明确要求“彻底推翻重做/更换整套版式”时，才允许返回 `{\"mode\": \"rewrite\", \"html\": \"<!DOCTYPE html>...</html>\"}`。\n"
    "3. 请直接输出纯 JSON，不要包含任何多余解释文字。"
)


def _try_resolve_surgical_html_response(raw_response: str, current_html: str) -> str | None:
    """Parse LLM response as a surgical patch JSON, or fall back to full HTML extraction if valid."""
    cleaned_json = clean_json_text(raw_response)
    if cleaned_json.startswith("{") and cleaned_json.endswith("}"):
        try:
            parsed = json.loads(cleaned_json)
            if isinstance(parsed, dict):
                mode = str(parsed.get("mode") or "patch").strip().lower()
                if mode == "patch" and isinstance(parsed.get("patches"), list):
                    patched_html, applied, failed = apply_html_patches(current_html, parsed["patches"])
                    msg = f"Surgical patch applied={applied}, failed={failed}"
                    logger.info(msg)
                    print(f"[SurgicalPatch] {msg}", flush=True)
                    if applied > 0 and "<html" in patched_html.lower() and "</html>" in patched_html.lower():
                        return patched_html
                elif mode == "rewrite" and isinstance(parsed.get("html"), str):
                    rewritten = clean_html_text(parsed["html"])
                    if "<html" in rewritten.lower() and "</html>" in rewritten.lower():
                        return rewritten
        except json.JSONDecodeError:
            pass

    html_code = clean_html_text(raw_response)
    if "<html" in html_code.lower() and "</html>" in html_code.lower():
        return html_code
    return None


def clean_json_text(raw: str) -> str:
    """Strip reasoning <think> blocks, markdown code fences, and isolate the outermost JSON object."""
    text = (raw or "").strip()
    text = re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE).strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        text = text[first_brace : last_brace + 1]
    return text.strip()


def clean_html_text(raw: str) -> str:
    """Strip <think> blocks and extract clean standalone HTML document."""
    text = (raw or "").strip()
    text = re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE).strip()

    fence_match = re.search(r"```(?:html)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    lower = text.lower()
    start_idx = lower.find("<!doctype html")
    if start_idx == -1:
        start_idx = lower.find("<html")
    end_idx = lower.rfind("</html>")
    if start_idx != -1:
        if end_idx != -1 and end_idx > start_idx:
            text = text[start_idx : end_idx + len("</html>")]
        else:
            text = text[start_idx:]
    return text.strip()


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge patch into base without mutating either input."""
    result = deepcopy(base)
    for key, value in (patch or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


_MOCK_THEMES: list[tuple[tuple[str, ...], dict[str, Any]]] = [
    (
        ("黑金", "暗黑", "黑底", "奢华", "高端黑"),
        {
            "bg_start": "#0F0F12",
            "bg_end": "#1E1B18",
            "card_bg": "rgba(28, 25, 23, 0.88)",
            "card_border": "rgba(212, 175, 55, 0.42)",
            "stage_bg": "rgba(28, 25, 23, 0.78)",
            "text_primary": "#FAF5E8",
            "text_secondary": "#D6C7A9",
            "accent": "#EAB308",
            "accent_soft": "rgba(234, 179, 8, 0.16)",
            "accent_text": "#18181B",
            "bar_bg": "#D4AF37",
            "bar_text": "#18181B",
            "glow_primary": "rgba(234, 179, 8, 0.25)",
            "glow_secondary": "rgba(245, 158, 11, 0.18)",
            "is_dark": True,
        },
    ),
    (
        ("科技蓝", "深蓝", "商务蓝", "极客蓝"),
        {
            "bg_start": "#081226",
            "bg_end": "#0F2447",
            "card_bg": "rgba(15, 35, 68, 0.78)",
            "card_border": "rgba(56, 189, 248, 0.34)",
            "stage_bg": "rgba(15, 35, 68, 0.72)",
            "text_primary": "#F0F9FF",
            "text_secondary": "#BAE6FD",
            "accent": "#38BDF8",
            "accent_soft": "rgba(56, 189, 248, 0.18)",
            "accent_text": "#082F49",
            "bar_bg": "#38BDF8",
            "bar_text": "#082F49",
            "glow_primary": "rgba(56, 189, 248, 0.28)",
            "glow_secondary": "rgba(99, 102, 241, 0.22)",
            "is_dark": True,
        },
    ),
    (
        ("莫兰迪", "清冷绿", "薄荷绿", "森系", "绿色"),
        {
            "bg_start": "#EDF5F0",
            "bg_end": "#D8EAE0",
            "card_bg": "rgba(255, 255, 255, 0.86)",
            "card_border": "rgba(16, 185, 129, 0.24)",
            "stage_bg": "rgba(255, 255, 255, 0.76)",
            "text_primary": "#0F291E",
            "text_secondary": "#3F6254",
            "accent": "#059669",
            "accent_soft": "#D1FAE5",
            "accent_text": "#FFFFFF",
            "bar_bg": "#064E3B",
            "bar_text": "#ECFDF5",
            "glow_primary": "rgba(16, 185, 129, 0.24)",
            "glow_secondary": "rgba(52, 211, 153, 0.18)",
            "is_dark": False,
        },
    ),
    (
        ("樱花粉", "粉色", "少女", "甜美"),
        {
            "bg_start": "#FFF5F7",
            "bg_end": "#FCE2E9",
            "card_bg": "rgba(255, 255, 255, 0.88)",
            "card_border": "rgba(236, 72, 153, 0.24)",
            "stage_bg": "rgba(255, 255, 255, 0.78)",
            "text_primary": "#3B0A20",
            "text_secondary": "#7A3E58",
            "accent": "#DB2777",
            "accent_soft": "#FCE7F3",
            "accent_text": "#FFFFFF",
            "bar_bg": "#831843",
            "bar_text": "#FDF2F8",
            "glow_primary": "rgba(236, 72, 153, 0.22)",
            "glow_secondary": "rgba(244, 114, 182, 0.20)",
            "is_dark": False,
        },
    ),
    (
        ("奶油", "暖白", "米白", "浅色"),
        {
            "bg_start": "#FBF8F3",
            "bg_end": "#F2E9DC",
            "card_bg": "rgba(255, 255, 255, 0.90)",
            "card_border": "rgba(180, 83, 9, 0.22)",
            "stage_bg": "rgba(255, 255, 255, 0.78)",
            "text_primary": "#292524",
            "text_secondary": "#57534E",
            "accent": "#D97706",
            "accent_soft": "#FEF3C7",
            "accent_text": "#FFFFFF",
            "bar_bg": "#292524",
            "bar_text": "#FAFAF9",
            "glow_primary": "rgba(217, 119, 6, 0.20)",
            "glow_secondary": "rgba(245, 158, 11, 0.16)",
            "is_dark": False,
        },
    ),
]


def _detect_theme_override(text: str) -> dict[str, Any] | None:
    """Detect color theme hints from Chinese prompt or revision text."""
    for keywords, theme in _MOCK_THEMES:
        if any(kw in text for kw in keywords):
            return deepcopy(theme)
    return None


def _extract_quoted_or_clause(text: str, prefixes: tuple[str, ...]) -> str | None:
    """Extract a target phrase from Chinese revision phrases like 主标题改为'...'."""
    for prefix in prefixes:
        pattern = (
            re.escape(prefix)
            + r"""\s*[：:为成]?\s*[“"'「【]?([^”"'」】\n，,；;。]+)[”"'」】]?"""
        )
        m = re.search(pattern, text)
        if m:
            candidate = m.group(1).strip()
            for stop in ("，配色", ",配色", "并且", "同时", "然后", "配色"):
                if stop in candidate:
                    candidate = candidate.split(stop, 1)[0].strip()
            if candidate:
                return candidate
    return None


def _build_mock_initial_design(preset: dict[str, Any], instruction: str) -> dict[str, Any]:
    """Generate a polished mock Design JSON tailored to preset_id and instruction."""
    preset_id = preset["id"]
    topic = instruction.strip().rstrip("。.!！")
    short_topic = topic if len(topic) <= 18 else topic[:16] + "…"
    theme_override = _detect_theme_override(instruction)

    if preset_id == "social_xhs_cover":
        style_key = "default"
        if any(k in instruction for k in ("杂志", "极简", "文艺", "阅读", "书单")):
            style_key = "editorial"
        elif any(k in instruction for k in ("科技", "赛博", "暗黑", "极客", "代码", "AI")):
            style_key = "cyber"
        elif any(k in instruction for k in ("大字报", "爆款", "醒目", "避坑", "反常识")):
            style_key = "impact"
        design: dict[str, Any] = {
            "style_key": style_key,
            "eyebrow": "2026 深度实测 · 避坑指南",
            "title": f"{short_topic}\n新手也能一次做对",
            "highlight_word": "一次做对",
            "subtitle": f"围绕「{short_topic}」提炼 3 个高转化核心动作，照抄就能出片",
            "badges": ["实测有效", "零门槛上手", "建议收藏"],
            "callout_card": {
                "kicker": "本篇核心亮点",
                "body": f"拆解「{short_topic}」的底层逻辑与常见误区，附可直接复用的关键模板。",
                "cta": "点击看干货",
            },
            "footer_tag": "@设计实验室 · 小红书高点击封面",
            "visual_prompt": "minimalist warm studio gradient background with soft ambient light, no text",
            "theme": {
                "bg_start": "#FFF8F2",
                "bg_end": "#FDECE2",
                "card_bg": "rgba(255, 255, 255, 0.88)",
                "card_border": "rgba(255, 107, 74, 0.24)",
                "text_primary": "#18181B",
                "text_secondary": "#52525B",
                "accent": "#FF4D4F",
                "accent_soft": "#FFE8E6",
                "glow_primary": "rgba(255, 107, 74, 0.28)",
                "glow_secondary": "rgba(255, 193, 7, 0.22)",
                "is_dark": False,
            },
            "layout": {"title_size": 74, "align": "left"},
        }
    elif preset_id == "ecom_product_hero":
        design = {
            "brand_tag": "OFFICIAL · 旗舰甄选",
            "promo_badge": "限时直降 15%",
            "title": f"{short_topic}\n质感升级 · 闭眼入",
            "subtitle": "严选核心材质与人体工学设计，兼顾颜值与高性价比体验",
            "product_caption": f"{short_topic} · 正品保障极速直发",
            "selling_points": [
                {"title": "高阶质感", "desc": "细节打磨细腻耐用"},
                {"title": "强效实用", "desc": "高频场景轻松胜任"},
                {"title": "售后保障", "desc": "官方质保退换无忧"},
            ],
            "price_bar": {
                "label": "大促到手价",
                "price": "¥199",
                "original_price": "日常价 ¥299",
                "cta": "顺丰包邮 · 赠好礼",
            },
            "visual_prompt": "clean commercial e-commerce studio pedestal lighting background, no text",
            "theme": {
                "bg_start": "#F7F4EF",
                "bg_end": "#EAE3D7",
                "stage_bg": "rgba(255, 255, 255, 0.74)",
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
            "layout": {"title_size": 76},
        }
    elif preset_id == "marketing_promo_poster":
        design = {
            "style_key": "default",
            "eyebrow": "2026 品牌超级活动日",
            "urgency_badge": "限时 72 小时",
            "title": f"{short_topic}\n年度巅峰特惠",
            "subtitle": "全年低价直降叠加专属权益，现在锁定席位享额外加赠",
            "offer_anchor": {
                "label": "活动限时到手价",
                "main_value": "¥299",
                "unit": "起",
                "original_value": "官方日常价 ¥599",
                "sub_note": "前 500 名下单额外加赠定制礼盒",
            },
            "benefits": [
                {"tag": "权益 01", "title": "官方直降", "desc": "立减 50% 无需复杂凑单"},
                {"tag": "权益 02", "title": "好礼加赠", "desc": "下单即送配套周边套装"},
                {"tag": "权益 03", "title": "全程价保", "desc": "买贵退差售后无忧保障"},
            ],
            "deadline": "活动截止：2026 年 12 月 31 日 23:59",
            "cta_text": "立即抢占优惠 →",
            "footer_note": "活动解释权归品牌方所有",
            "visual_prompt": "luxury crimson and warm gold commercial stage lighting background, no text",
            "title_size": 86,
            "subtitle_size": 32,
        }
    elif preset_id == "ecom_selling_points":
        design = {
            "style_key": "default",
            "eyebrow": "CORE PERFORMANCE · 核心卖点解析",
            "spec_highlight": "PRO GRADE · 实验室实测",
            "title": f"{short_topic}\n三大硬核结构升级",
            "subtitle": "严选耐用材质与精密工艺，每一项参数都为高频日常体验而生",
            "spec_cards": [
                {"metric": "316L", "title": "医用级核心材质", "desc": "耐腐蚀抗氧化，使用更安心"},
                {"metric": "24H", "title": "长效稳定表现", "desc": "全天候高负荷运行依旧稳定"},
                {"metric": "185g", "title": "轻量便携机身", "desc": "通勤出行单手轻松携带"},
            ],
            "trust_badges": ["权威机构安全认证", "1 年只换不修质保", "顺丰官方极速包邮"],
            "visual_prompt": "clean minimal cool light grey studio product backdrop, no text",
            "title_size": 72,
            "subtitle_size": 30,
        }
    elif preset_id == "social_info_card":
        design = {
            "style_key": "default",
            "eyebrow": "知识清单 · BRIEFING CARD",
            "page_badge": "01 / 精华卡片",
            "title": f"{short_topic}\n核心方法论清单",
            "subtitle": "拆解可立即落地的 4 条关键动作，建议收藏反复对照执行",
            "points": [
                {"tag": "第一步", "title": "明确核心目标与边界", "desc": "先定义受众与交付标准，再着手执行细节"},
                {"tag": "第二步", "title": "建立标准化复用模板", "desc": "把高频动作固化成固定结构，减少重复试错"},
                {"tag": "第三步", "title": "利用工具放大产能", "desc": "让自动化流水线承担机械步骤，聚焦创意决策"},
                {"tag": "第四步", "title": "建立闭环复盘质检", "desc": "每次输出前核查关键质量红线，持续迭代"},
            ],
            "summary_box": {
                "label": "今日金句总结",
                "quote": "把偶然的好结果沉淀成确定性的系统，才是长期提效的本质。",
            },
            "footer_tag": "@效率方法论 · 干货清单卡",
            "visual_prompt": "minimalist sage green soft paper texture background, clean negative space, no text",
            "title_size": 66,
            "subtitle_size": 28,
        }
    elif preset_id == "social_carousel_suite" or preset.get("engine") == "team":
        count_match = re.search(r"(\d+)\s*[页张]", instruction)
        page_count = min(8, max(3, int(count_match.group(1)))) if count_match else 4
        pages: list[dict[str, Any]] = [
            {
                "page_no": 1,
                "layout": "cover",
                "page_layout": "cover",
                "page_indicator": f"01 / {page_count:02d}",
                "eyebrow": "系列干货深度拆解",
                "title": f"{short_topic}\n一图看懂核心全貌",
                "subtitle": f"围绕「{short_topic}」提炼 {page_count} 页精华攻略，建议收藏慢慢看。",
                "tags": ["核心拆解", "实操方法论", "避坑清单"],
                "teaser_label": "本篇导览",
                "teaser": "从底层认知到可执行动作，逐页拆解可直接复用的关键步骤。",
                "cta": "左滑看第 2 页 →",
            }
        ]
        for idx in range(2, page_count):
            pages.append(
                {
                    "page_no": idx,
                    "layout": "points",
                    "page_layout": "points",
                    "page_indicator": f"{idx:02d} / {page_count:02d}",
                    "eyebrow": f"PART {idx - 1} · 关键模块",
                    "title": f"重点步骤 {idx - 1}：建立高效执行路径",
                    "subtitle": f"围绕「{short_topic}」拆解第 {idx - 1} 阶段的高效做法与常见误区。",
                    "points": [
                        {"title": f"动作 {idx - 1}.1：明确目标与标准", "desc": "先锁定核心交付物与受众场景，避免无序试错。"},
                        {"title": f"动作 {idx - 1}.2：拆解标准化流程", "desc": "将关键步骤沉淀成清单，确保每次输出质量稳定。"},
                        {"title": f"动作 {idx - 1}.3：避开低效常见误区", "desc": "先跑通最小闭环并收集反馈，再逐步打磨细节。"},
                    ],
                    "cta": f"左滑看第 {idx + 1} 页 →",
                }
            )
        pages.append(
            {
                "page_no": page_count,
                "layout": "summary",
                "page_layout": "summary",
                "page_indicator": f"{page_count:02d} / {page_count:02d}",
                "eyebrow": "SUMMARY · 全篇复盘",
                "title": "一图带走行动清单",
                "subtitle": "照着以下 3 步立刻落地，让经验真正转化为稳定产出。",
                "points": [
                    {"title": "第一步：选定核心切入场景", "desc": "优先攻克最高频且最容易验证成果的问题。"},
                    {"title": "第二步：复用本套框架模板", "desc": "按结构填入真实案例与核心数据指标。"},
                ],
                "summary_label": "今日核心金句",
                "summary_quote": "把复杂问题拆成可复制的清单，你就已经跑赢了 80% 的试错者。",
                "cta": "点赞收藏防走丢 ★",
            }
        )
        design = {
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
            "pages": pages,
        }
    elif preset_id == "office_doc_to_ppt":
        design = {
            "theme": {
                "bg_start": "#F5F7FB",
                "bg_end": "#EDF2FA",
                "card_bg": "#FFFFFF",
                "card_border": "#DCE4F2",
                "text_primary": "#1B2432",
                "text_secondary": "#5B6B7F",
                "accent": "#1E50B5",
                "accent_soft": "#E8EFFC",
                "deep": "#14264A",
                "deep_soft": "#24406F",
                "grid": "#E9EEF7",
                "is_dark": False,
            },
            "pages": [
                {
                    "page_no": 1,
                    "layout_type": "cover",
                    "section_index": "01 / OVERVIEW",
                    "badge": "2026 企业级方案汇报",
                    "title": f"{short_topic}\n核心内容精炼汇报",
                    "subtitle": "自动提炼文档重点结构，生成 16:9 原生可编辑商业演示文稿。",
                    "meta": "企业数字化与 AI 创新中心 / 2026 年 12 月",
                },
                {
                    "page_no": 2,
                    "layout_type": "split_cards",
                    "section_index": "02 / DIAGNOSIS",
                    "eyebrow": "业务痛点诊断",
                    "title": "三类重复劳动正在拖慢业务交付节奏",
                    "subtitle": "信息孤岛、内容产出慢、响应标准不统一是当前最突出的三类成本黑洞。",
                    "bullet_points": [
                        {"heading": "信息孤岛严重", "detail": "ERP、CRM 与本地表格数据割裂，员工每天需大量机械对账。"},
                        {"heading": "内容物料产出慢", "detail": "海报、详情页与周报高度依赖外包，单次交付周期长达数天。"},
                        {"heading": "响应标准不统一", "detail": "客服与销售跟进全凭个人经验，线索转化率波动明显。"},
                    ],
                    "cards": [
                        {"heading": "多源数据自动解析", "detail": "无缝对接本地文档、企业微信与电商后台，自动提取结构化业务信息。"},
                        {"heading": "多角色智能体协作", "detail": "把复杂任务拆解为标准流水线，由专属智能体接力完成并自动纠错。"},
                        {"heading": "私有化与全链路交付", "detail": "支持本地独立部署，成果可直接导出为可编辑 PPTX 与标准化报表。"},
                    ],
                },
                {
                    "page_no": 3,
                    "layout_type": "kpi_grid",
                    "section_index": "03 / METRICS",
                    "eyebrow": "试点量化成效",
                    "title": "首批 12 家试点企业关键指标全面达标",
                    "subtitle": "过去 90 天试点数据口径：对比人工基线流程。",
                    "key_metrics": [
                        {"value": "320", "unit": "%", "label": "综合人效提升", "note": "单人日均处理工单量翻三倍以上"},
                        {"value": "78", "unit": "%", "label": "物料成本下降", "note": "从平均 450 元/套降至不足 100 元/套"},
                        {"value": "98.6", "unit": "%", "label": "流程准确率", "note": "引入多模态与规则双重质检后返工率降至 1.4%"},
                    ],
                    "conclusion": "核心结论：三类痛点均已形成可复用的自动化交付能力，建议进入规模化推广阶段。",
                },
                {
                    "page_no": 4,
                    "layout_type": "timeline",
                    "section_index": "04 / ROADMAP",
                    "eyebrow": "实施路线图",
                    "title": "分三阶段平稳落地并持续释放 ROI",
                    "subtitle": "以周为颗粒度推进，每个阶段都设定明确交付物与验收标准。",
                    "steps": [
                        {"phase": "第 1~2 周", "title": "痛点诊断与 MVP 搭建", "desc": "梳理 2~3 个最高频重复流程，完成核心工作流编排与本地化部署。"},
                        {"phase": "第 3~4 周", "title": "试点运行与规则调优", "desc": "接入真实业务数据跑通闭环，根据一线反馈微调提示词与质检阈值。"},
                        {"phase": "第 2 个月起", "title": "全员推广与能力复制", "desc": "沉淀企业专属 SOP 模板库，逐步向财务、法务与多渠道营销扩展。"},
                    ],
                },
                {
                    "page_no": 5,
                    "layout_type": "closing",
                    "section_index": "05 / NEXT STEP",
                    "eyebrow": "总结与行动号召",
                    "headline": "把重复劳动交给智能体，让团队专注高价值决策与创意",
                    "subtext": "建议下周启动首批业务部门需求对齐会，力争在 14 天内交付首个可运行自动化工作流。",
                    "actions": [
                        {"time": "下周", "label": "需求对齐会", "desc": "聚集业务与 IT 团队确认首批场景与验收口径。"},
                        {"time": "14 天", "label": "首个工作流上线", "desc": "交付可运行流程并完成灰度验证。"},
                        {"time": "90 天", "label": "全面推广", "desc": "复制到财务、法务与多渠道营销场景。"},
                    ],
                },
            ],
        }
    elif preset.get("engine") == "video":
        design = {
            "title": f"{short_topic} · 商业短视频分镜脚本",
            "aspect_ratio": "16:9",
            "style_summary": "电影级棚拍质感，柔和自然光影与细腻特写运动镜头",
            "shots": [
                {
                    "shot_no": 1,
                    "duration_sec": 5,
                    "camera_movement": "缓慢推镜特写（Slow push-in）",
                    "visual_desc": f"聚焦「{short_topic}」核心主体，通透自然光线洒落表面，细节质感清晰锐利。",
                    "audio_and_voiceover": "清脆环境开场音效，配沉稳质感旁白",
                    "prompt_en": f"Cinematic commercial hero shot of {short_topic}, slow smooth push-in camera movement, crystal sharp details, natural golden hour lighting, shallow depth of field, 4k photorealistic, no text",
                    "prompt_zh": f"商业大片质感特写镜头，{short_topic}主体置于自然光影桌面，缓慢稳步推进镜头的特写画面，质感锐利高级",
                },
                {
                    "shot_no": 2,
                    "duration_sec": 5,
                    "camera_movement": "半环绕跟拍（Smooth 45-degree orbit）",
                    "visual_desc": f"镜头沿「{short_topic}」侧面轻盈半环绕移动，展现层次轮廓与使用体验氛围。",
                    "audio_and_voiceover": "轻快现代节奏鼓点渐入",
                    "prompt_en": f"Smooth 45-degree orbital camera pan around {short_topic}, dynamic specular highlights, crisp studio backdrop, commercial product film aesthetic, 4k photorealistic",
                    "prompt_zh": f"镜头沿主体 45 度轻盈平滑环绕运动，高光流动与背景景深层次分明，展示高级质感与动态呼吸感",
                },
                {
                    "shot_no": 3,
                    "duration_sec": 5,
                    "camera_movement": "微拉远定格（Slow pull-back & hero freeze）",
                    "visual_desc": f"镜头缓缓微拉远呈现出完整使用场景与高级留白构图，收口品牌记忆点。",
                    "audio_and_voiceover": "品牌 Slogan 收尾落音",
                    "prompt_en": f"Gentle pull-back establishing hero frame of {short_topic} in curated minimalist lifestyle setting, clean negative space, warm balanced highlights, commercial film finale, 4k photorealistic",
                    "prompt_zh": f"镜头柔和微拉远定格全景，呈现极简高级生活方式场景与干净品牌留白构图",
                },
            ],
        }
    else:
        ppt_style = "data" if any(k in instruction for k in ("数据", "指标", "KPI", "增长", "复盘", "业绩")) else "default"
        design = {
            "style_key": ppt_style,
            "section_index": "01 / EXECUTIVE SUMMARY",
            "eyebrow": "商业战略与业务汇报",
            "title": f"{short_topic}\n关键增长路径与落地结论",
            "subtitle": f"围绕「{short_topic}」构建可量化指标体系，推动组织协同与商业结果倍增。",
            "bullet_points": [
                {"heading": "核心洞察先行", "detail": "聚焦高价值客群与关键转化漏斗瓶颈"},
                {"heading": "标准化流程落地", "detail": "沉淀可复制方法论，降低跨团队试错成本"},
                {"heading": "数据闭环驱动", "detail": "建立周度复盘机制，持续优化投入产出比"},
            ],
            "key_metrics": [
                {"value": "+142%", "label": "核心业务增速", "note": "季度同比显著跃升"},
                {"value": "3.2x", "label": "交付人效提升", "note": "自动化流水线赋能"},
                {"value": "98.4%", "label": "关键 SLA 达成", "note": "质量与稳定性双达标"},
            ],
            "presenter": "Design Studio Engine · 商业汇报专版",
            "visual_prompt": "minimalist dark executive presentation abstract geometric lighting background, no text",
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
            "layout": {"title_size": 64},
        }

    if theme_override:
        design["theme"] = deep_merge(design.get("theme", {}), theme_override)
    return design


def _build_mock_revision_design(
    preset: dict[str, Any],
    instruction: str,
    current_design: dict[str, Any],
) -> dict[str, Any]:
    """Apply deterministic local updates to current_design based on Chinese revision cues."""
    updated = deepcopy(current_design)

    new_title = _extract_quoted_or_clause(
        instruction,
        ("主标题改为", "主标题改成", "主标题换为", "标题改为", "标题改成", "把主标题改为", "把主标题改成", "把标题改为", "把标题改成"),
    )
    if isinstance(updated.get("pages"), list) and updated["pages"]:
        first_page = updated["pages"][0]
        if isinstance(first_page, dict):
            if new_title:
                first_page["title"] = new_title
            new_sub = _extract_quoted_or_clause(
                instruction,
                ("副标题改为", "副标题改成", "把副标题改为", "把副标题改成"),
            )
            if new_sub:
                first_page["subtitle"] = new_sub
        theme_override = _detect_theme_override(instruction)
        if theme_override:
            updated["theme"] = deep_merge(updated.get("theme", {}), theme_override)
        return updated

    if new_title:
        updated["title"] = new_title
        if "highlight_word" in updated:
            if len(new_title) >= 4:
                updated["highlight_word"] = new_title[-4:]
            else:
                updated["highlight_word"] = new_title

    new_subtitle = _extract_quoted_or_clause(
        instruction,
        ("副标题改为", "副标题改成", "把副标题改为", "把副标题改成"),
    )
    if new_subtitle:
        updated["subtitle"] = new_subtitle

    theme_override = _detect_theme_override(instruction)
    if theme_override:
        updated["theme"] = deep_merge(updated.get("theme", {}), theme_override)
    elif not new_title and not new_subtitle:
        updated["subtitle"] = f"{updated.get('subtitle', '')}（已按要求微调：{instruction.strip()[:24]}）"

    return updated


async def generate_design_json(
    preset: dict[str, Any],
    instruction: str,
    current_design: dict[str, Any] | None = None,
    history: list[dict[str, Any]] | None = None,
    is_revision: bool = False,
) -> dict[str, Any]:
    """Generate or revise structured Design JSON via OpenAI-compatible LLM or mock fallback."""
    if not settings.llm_api_key:
        if is_revision and current_design:
            return _build_mock_revision_design(preset, instruction, current_design)
        return _build_mock_initial_design(preset, instruction)

    client = AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=120.0,
        max_retries=4,
    )

    system_prompt = preset.get("system_prompt", "请输出合法的 JSON 对象。")
    if is_revision and current_design:
        user_content = (
            "这是一次【局部微调】请求。请基于当前生效的 Design JSON，仅按用户新指令修改需要调整的字段，"
            "其余未提及字段尽量保持一致，输出完整的更新后纯 JSON：\n\n"
            f"当前 Design JSON：\n{json.dumps(current_design, ensure_ascii=False, indent=2)}\n\n"
            f"用户修改指令：{instruction}"
        )
    else:
        history_snippet = ""
        if history:
            recent = [f"{item.get('role', 'user')}: {item.get('content', '')}" for item in history[-6:]]
            history_snippet = "\n历史上下文：\n" + "\n".join(recent)
        user_content = f"用户设计需求：{instruction}{history_snippet}\n请严格按 Schema 输出纯 JSON。"

    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]

    last_raw = ""
    for attempt in range(2):
        try:
            response = await client.chat.completions.create(
                model=settings.llm_model,
                messages=messages,  # type: ignore[arg-type]
                temperature=0.4,
                max_tokens=8192,
            )
        except APIConnectionError:
            await asyncio.sleep(5)
            response = await client.chat.completions.create(
                model=settings.llm_model,
                messages=messages,  # type: ignore[arg-type]
                temperature=0.4,
                max_tokens=8192,
            )
        last_raw = response.choices[0].message.content or ""
        cleaned = clean_json_text(last_raw)
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                return parsed
            raise ValueError("LLM did not return a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            if attempt == 0:
                messages.append({"role": "assistant", "content": last_raw})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"你刚才输出的内容无法被 json.loads 解析（错误：{exc}）。"
                            "请立即修复格式问题，只输出严格合法的单个 JSON 对象，不要包含任何 Markdown 代码块或多余文字。"
                        ),
                    }
                )
            else:
                raise RuntimeError(f"LLM JSON 解析失败（已重试 1 次）：{exc}") from exc

    raise RuntimeError("Unexpected LLM JSON generation termination")


_IMAGE_SLOTS_PROTOCOL = """
【图文混排配图槽位规划规则（image_slots，每页最多 1~2 个）】
每个配图槽位 JSON 字段规范：
{"slot_id": "hero_photo", "source": "user_file | ai_generate", "prompt": "无文字的高质感摄影提示词（与当前主题/series_dna 色调一致）", "aspect_ratio": "16:9 | 3:4 | 1:1", "cutout": false}
决策铁律：
1. 若用户已传入实物/产品/场景图片：优先安排 `"source": "user_file"`（可附 `"file_index": 0`）；如属于产品主图/贴纸叠层等需透明主体融入画布的场景，设 `"cutout": true`（引擎会自动用 rembg 抠除背景）。
2. 若用户未传图片、但主题/本页强依赖摄影氛围与质感（如咖啡、茶饮、美食、烘焙、美妆护肤、旅行风景、实体产品、生活方式封面），主动声明 1 个 `"source": "ai_generate"` 槽位，编写**绝对无文字、无水印、构图简洁留白**的高质感摄影提示词，`aspect_ratio` 从 `"16:9" / "3:4" / "1:1"` 中选最贴合画布与构图区域的尺寸。
3. 纯数据图表页、纯流程架构页或极简纯文字海报可省略 `image_slots` 或设为 `[]`。
""".strip()

_ECHARTS_FREEFORM_RULES = """
【离线 ECharts 真实数据图表铁律（遇到增长趋势 / 占比分布 / 多维对比数据优先使用）】
1. 当需求或页面数据包含具体数值序列（如季度营收 Q1~Q4、同比增长、市场占比饼环图、多维对比柱状/折线图）时，**必须优先使用 ECharts 容器**渲染真实精确图表，不要手写简陋 SVG 柱条或假数据：
   `<div class="chart-box" style="width: 100%; height: 340px;" data-echarts-option='{"animation":false,"backgroundColor":"transparent",...}'></div>`
2. 严禁引入外部 CDN 脚本或手写 `<script src="...echarts...">`；引擎检测到 `data-echarts-option` 会自动离线注入本地 `echarts.min.js`（`renderer: 'svg'`）完成无动画 2x 高清渲染。
3. 属性写作铁律：
   - 外层用单引号 `data-echarts-option='...'`，内部必须是严格合法 JSON（双引号键名和字符串，严禁注释/尾部逗号/JS 函数 formatter）；
   - 必须显式设置 `"animation": false` 与 `"backgroundColor": "transparent"`；
   - 容器元素必须拥有明确的 CSS 像素宽度与高度（如 `width: 100%; height: 320px;`），避免高度塌陷；
   - `color`、坐标轴线 `splitLine.lineStyle.color`、坐标轴/标签文字 `color` 必须严格对齐当前配色 / `series_dna` HEX 色值；
   - 请通过 `grid` 留足上下左右边距（如 `left: 56, right: 24, top: 38, bottom: 36`），并开启系列数值标签 `label: { "show": true, "position": "top" }` 让阅读一目了然。
""".strip()


def _format_media_assets_prompt(media_assets: dict[str, str] | None) -> str:
    """Format resolved local media_assets dict for freeform HTML generators."""
    if not media_assets:
        return ""
    lines = [
        "\n\n【本地实拍 / AI 摄影配图资产（必须真实嵌入 `<img>`，严禁编造外部 URL）】",
        "以下配图已准备好本地 `file:///` 路径：",
    ]
    for slot_id, uri in media_assets.items():
        lines.append(f"- 槽位 `{slot_id}` → `{uri}`")
    lines.extend(
        [
            "图文混排排版铁律：",
            "1. 必须使用 `<img src=\"对应的 file:/// 地址\" alt=\"...\" />` 将上述配图自然融入画面，配合 `object-fit: cover; display: block;`、圆角/不对称裁切、渐变遮罩（`linear-gradient` scrim）或叠层排版。",
            "2. **严禁**编造任何 `https://...` / `http://...` 占位图链接，必须原封不动使用上面给出的 `file:///` 地址。",
            "3. 若图片上叠加标题文字，必须添加半透明渐变遮罩衬底保证高对比度，且避免文字挡住主体中心。",
        ]
    )
    return "\n".join(lines)


async def plan_freeform_media(
    user_prompt: str,
    canvas: dict[str, Any],
    attached_files: list[str] | None = None,
    brand_prompt: str = "",
) -> dict[str, Any]:
    """Plan optional photography/image_slots for a standalone freeform canvas."""
    photo_keywords = (
        "咖啡", "手冲", "拿铁", "美式", "茶", "奶茶", "美食", "烘焙", "甜品", "蛋糕",
        "餐饮", "美妆", "护肤", "香水", "口红", "旅行", "风景", "酒店", "民宿", "摄影",
        "实拍", "新品", "产品", "包装", "礼盒", "杯", "瓶", "探店", "穿搭",
    )
    w = int(canvas.get("width", 900))
    h = int(canvas.get("height", 1200))
    default_ratio = "16:9" if w > h * 1.2 else ("1:1" if abs(w - h) < 120 else "3:4")
    has_files = bool(attached_files)
    wants_cutout = any(k in (user_prompt or "") for k in ("抠图", "透明底", "去背景", "白底", "商品主体"))

    if not settings.llm_api_key:
        slots: list[dict[str, Any]] = []
        if attached_files:
            for idx, _fp in enumerate(attached_files[:2]):
                slots.append(
                    {
                        "slot_id": "hero_photo" if idx == 0 else f"sub_photo_{idx}",
                        "source": "user_file",
                        "file_index": idx,
                        "prompt": "",
                        "aspect_ratio": default_ratio,
                        "cutout": wants_cutout,
                    }
                )
        elif any(kw in (user_prompt or "") for kw in photo_keywords):
            slots.append(
                {
                    "slot_id": "hero_photo",
                    "source": "ai_generate",
                    "prompt": f"{user_prompt.strip()[:120]}，高端商业静物摄影构图，柔和自然光影，画面干净有呼吸感，无文字无水印",
                    "aspect_ratio": default_ratio,
                    "cutout": False,
                }
            )
        return {"visual_direction": "freeform_media", "image_slots": slots}

    files_summary = (
        "用户上传了以下本地图片文件（可作为 user_file 使用）：\n"
        + "\n".join(f"- file_index={i}: {Path(p).name}" for i, p in enumerate(attached_files or []))
        if has_files
        else "用户未上传任何本地图片文件。"
    )
    brand_block = f"\n\n{brand_prompt.strip()}" if brand_prompt.strip() else ""
    system_prompt = (
        "你是一位商业视觉创意总监，负责判断是否需要在自由排版画布中嵌入实拍图或 AI 摄影配图。\n"
        f"{_IMAGE_SLOTS_PROTOCOL}{brand_block}\n\n"
        "只输出一个严格合法的 JSON 对象（禁止 Markdown 代码块）：\n"
        '{"visual_direction": "简短构图融合建议", "image_slots": [...]}\n'
        "说明：如画面强依赖摄影质感（例如精品咖啡、美食、美妆、旅行、实体商品海报）且无用户原图，请务必至少规划 1 个 `ai_generate` 槽位（除非用户明确要求“纯矢量插画/纯文字/不要摄影图”）。"
    )
    user_content = (
        f"画布尺寸：{w}px × {h}px（建议配图比例 {default_ratio}）\n"
        f"用户设计需求：{user_prompt}\n"
        f"{files_summary}\n"
        "请输出 JSON。"
    )

    client = AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=45.0,
        max_retries=1,
    )
    try:
        response = await asyncio.wait_for(
            client.chat.completions.create(
                model=settings.llm_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                temperature=0.3,
                max_tokens=1536,
            ),
            timeout=50.0,
        )
        raw = response.choices[0].message.content or "{}"
        parsed = json.loads(clean_json_text(raw))
        if isinstance(parsed, dict):
            raw_slots = parsed.get("image_slots")
            slots = [dict(s) for s in raw_slots[:2] if isinstance(s, dict)] if isinstance(raw_slots, list) else []
            return {
                "visual_direction": str(parsed.get("visual_direction") or ""),
                "image_slots": slots,
            }
    except Exception as exc:
        logger.warning("单页媒体槽位规划失败，使用启发式回退：%s", exc)

    fallback_slots: list[dict[str, Any]] = []
    if attached_files:
        for idx in range(min(2, len(attached_files))):
            fallback_slots.append(
                {
                    "slot_id": "hero_photo" if idx == 0 else f"sub_photo_{idx}",
                    "source": "user_file",
                    "file_index": idx,
                    "prompt": "",
                    "aspect_ratio": default_ratio,
                    "cutout": wants_cutout,
                }
            )
    elif any(kw in (user_prompt or "") for kw in photo_keywords) and not any(
        neg in (user_prompt or "") for neg in ("纯矢量", "不要摄影图", "纯文字")
    ):
        fallback_slots.append(
            {
                "slot_id": "hero_photo",
                "source": "ai_generate",
                "prompt": f"{user_prompt.strip()[:120]}，商业微距或桌面质感摄影，浅景深自然光，画面干净留白，no text, no watermark",
                "aspect_ratio": default_ratio,
                "cutout": False,
            }
        )
    return {"visual_direction": "heuristic_media", "image_slots": fallback_slots}


def _build_mock_freeform_html(
    user_prompt: str,
    canvas: dict[str, Any],
    style_dna: str = "",
    current_html: str = "",
    fix_instructions: str = "",
    media_assets: dict[str, str] | None = None,
) -> str:
    """Offline fallback standalone HTML when LLM_API_KEY is not configured."""
    if current_html and fix_instructions:
        return current_html
    width = int(canvas.get("width", 900))
    height = int(canvas.get("height", 1200))
    title = user_prompt.strip()[:24] or "自由创意视觉设计"
    dna_note = "已参考视觉 DNA 复刻" if style_dna else "自由创意轨生成"
    hero_img_html = ""
    if media_assets:
        first_uri = next(iter(media_assets.values()))
        hero_img_html = (
            f'<div style="width:100%;height:{int(height * 0.44)}px;border-radius:16px;overflow:hidden;border:1px solid rgba(31,29,26,0.12);">'
            f'<img src="{first_uri}" alt="摄影配图" style="width:100%;height:100%;object-fit:cover;display:block;" />'
            f"</div>"
        )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: {width}px;
    height: {height}px;
    overflow: hidden;
    font-family: "PingFang SC", "Microsoft YaHei", "Noto Sans SC", sans-serif;
    background: linear-gradient(155deg, #F6F1E7 0%, #E9DFCE 100%);
    color: #1F1D1A;
  }}
  .canvas {{
    width: {width}px;
    height: {height}px;
    padding: 64px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    position: relative;
  }}
  .kicker {{ font-size: 22px; font-weight: 700; color: #7C5A3C; letter-spacing: 0.1em; }}
  h1 {{ font-size: 72px; line-height: 1.2; font-weight: 900; }}
  .footer {{ font-size: 20px; color: #5C5346; border-top: 1px solid rgba(31,29,26,0.2); padding-top: 18px; }}
</style>
</head>
<body>
  <div class="canvas">
    <div class="kicker">{dna_note}</div>
    <h1>{title}</h1>
    {hero_img_html}
    <div class="footer">Design Studio Engine · Creative Track</div>
  </div>
</body>
</html>"""


async def generate_freeform_html(
    system_prompt: str,
    user_prompt: str,
    canvas: dict[str, Any],
    style_dna: str = "",
    current_html: str = "",
    fix_instructions: str = "",
    attached_files: list[str] | None = None,
    brand_prompt: str = "",
    media_assets: dict[str, str] | None = None,
) -> str:
    """Generate or revise a standalone commercial HTML+CSS+SVG document."""
    if not settings.llm_api_key:
        return _build_mock_freeform_html(
            user_prompt=user_prompt,
            canvas=canvas,
            style_dna=style_dna,
            current_html=current_html,
            fix_instructions=fix_instructions,
            media_assets=media_assets,
        )

    width = int(canvas.get("width", 900))
    height = int(canvas.get("height", 1200))

    iron_rules = (
        f"\n\n【硬性商业设计铁律（必须 100% 遵守）】\n"
        f"1. 画布尺寸严格锁定：`html, body` 必须设置 `width: {width}px; height: {height}px; margin: 0; padding: 0; overflow: hidden; box-sizing: border-box;`，外层主容器也使用 `width: {width}px; height: {height}px; overflow: hidden;`。\n"
        f"2. 严禁任何外部网络资源：绝对禁止 `<link href='http...'>`、`@import url(...)`、`https://...` 图片、Google Fonts 或外部 CDN 脚本（仅可使用系统/传入的本地 `file:///` 配图与引擎自动注入的离线 `data-echarts-option`）。所有背景纹饰、网格与图标使用纯 CSS 与简洁内联 `<svg>`；严禁全屏 SVG `<filter>` / `feTurbulence`（会导致无头浏览器 2x 渲染内存溢出）。\n"
        f"3. 中文字体回退链：全局字体必须以 `\"PingFang SC\", \"Microsoft YaHei\", \"Noto Sans SC\", sans-serif` 为兜底；若是东方古典/杂志/书法意境，可优先指定本地衬线/书法字体栈如 `\"Songti SC\", \"STSong\", \"KaiTi\", \"FangSong\", \"SimSun\", \"PingFang SC\", \"Microsoft YaHei\", \"Noto Sans SC\", sans-serif`。\n"
        f"4. 安全留白与对比度：画布四周安全内边距必须 ≥ 48px（建议 56px~72px），严禁文字贴边或被裁切；前景文字与背景之间必须有高对比度。\n"
        f"5. 若用户要求竖排书法感文字，可使用 `writing-mode: vertical-rl; letter-spacing: 0.14em;` 并给足容器高度避免换行溢出。\n"
        f"6. 代码精简原则：保持单文件 HTML 结构精炼紧凑（约 150~260 行），SVG 使用简洁优雅的贝塞尔曲线与几何图形，严禁堆砌上百个冗余坐标点或冗长注释，确保一次完整闭合输出。\n"
        f"7. 只输出完整可独立渲染的单文件 HTML 代码（以 `<!DOCTYPE html>` 开头、`</html>` 结尾），不要附带任何解释性文字。\n\n"
        f"{_ECHARTS_FREEFORM_RULES}"
    )

    media_hint = _format_media_assets_prompt(media_assets)
    attachment_hint = media_hint
    if attached_files and not media_assets:
        placeholders = ", ".join(f"{{{{ATTACHED_IMAGE_{i}}}}}" for i in range(len(attached_files)))
        attachment_hint += (
            f"\n\n用户传入了 {len(attached_files)} 张本地图片素材。"
            f"如需展示在画面中，请直接使用占位符 `{placeholders}` 作为 `<img src=\"...\">` 的地址，渲染器会自动替换为高清本地资产。"
        )

    full_system = f"{(system_prompt or '').strip()}{iron_rules}"
    font_block = "\n\n" + get_font_prompt_catalog()
    brand_block = f"\n\n{brand_prompt.strip()}" if brand_prompt.strip() else ""
    full_system = f"{full_system}{font_block}{brand_block}"
    use_surgical_patch = bool(current_html and fix_instructions and not _is_full_rewrite_request(fix_instructions))

    if current_html and fix_instructions:
        style_block = f"\n\n【需保持的视觉 DNA 风格规范】\n{style_dna}" if style_dna else ""
        if use_surgical_patch:
            full_system = f"{full_system}{_SURGICAL_PATCH_PROTOCOL}"
            user_content = (
                "请基于下面现有的完整 HTML 代码，严格按照【修改/质检修正指令】输出 `{\"mode\": \"patch\", \"patches\": [{\"old\": \"...\", \"new\": \"...\"}]}` 精准补丁 JSON（严禁改动无关的 SVG、样式与结构）：\n\n"
                f"【修改/质检修正指令】\n{fix_instructions}\n\n"
                f"【原始设计需求参考】\n{user_prompt}{style_block}{attachment_hint}\n\n"
                f"【当前完整 HTML 代码】\n```html\n{current_html}\n```"
            )
        else:
            user_content = (
                "请基于下面现有的完整 HTML 代码，严格按照【修改/质检修正指令】进行修改，"
                "输出修改后的完整单文件 HTML：\n\n"
                f"【修改/质检修正指令】\n{fix_instructions}\n\n"
                f"【原始设计需求参考】\n{user_prompt}{style_block}{attachment_hint}\n\n"
                f"【当前完整 HTML 代码】\n```html\n{current_html}\n```"
            )
    elif style_dna:
        user_content = (
            "请严格按照以下从参考图中提取的【视觉 DNA】复刻同款版式结构、配色色值（HEX）、背景纹理、"
            "字体层级与装饰元素，但**必须将页面中的所有文案彻底替换为下面的【用户全新文案需求】**（严禁残留参考图中的旧文字）：\n\n"
            f"【目标画布尺寸】{width}px × {height}px\n\n"
            f"【参考图视觉 DNA】\n{style_dna}\n\n"
            f"【用户全新文案需求】\n{user_prompt}{attachment_hint}\n\n"
            "请直接输出完整的单文件 HTML 代码。"
        )
    else:
        user_content = (
            f"【目标画布尺寸】{width}px × {height}px\n"
            f"【用户创意需求】\n{user_prompt}{attachment_hint}\n\n"
            "请充分运用高级平面排版、纯 CSS 光影材质与精致内联 SVG 视觉元素，直接输出完整单文件 HTML 代码。"
        )

    client = AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=120.0,
        max_retries=4,
    )

    messages: list[dict[str, str]] = [
        {"role": "system", "content": full_system},
        {"role": "user", "content": user_content},
    ]

    last_raw = ""
    for attempt in range(2):
        for conn_try in range(3):
            try:
                response = await client.chat.completions.create(
                    model=settings.llm_model,
                    messages=messages,  # type: ignore[arg-type]
                    temperature=0.5,
                    max_tokens=16384,
                )
                break
            except APIConnectionError:
                if conn_try == 2:
                    raise
                await asyncio.sleep(5.0)
        last_raw = response.choices[0].message.content or ""
        if current_html and fix_instructions:
            resolved_html = _try_resolve_surgical_html_response(last_raw, current_html)
            if resolved_html:
                return resolved_html
            if attempt == 0:
                logger.warning("Surgical patch missed or invalid JSON; falling back to full HTML rewrite on retry.")
                messages.append({"role": "assistant", "content": last_raw})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "刚才的补丁未能精确匹配原 HTML。请直接输出修改后的完整单文件 HTML 代码"
                            "（必须以 <!DOCTYPE html> 开头并以 </html> 完整结尾，保持未修改元素原封不动）。"
                        ),
                    }
                )
                continue

        html_code = clean_html_text(last_raw)
        if "<html" in html_code.lower() and "</html>" in html_code.lower():
            return html_code
        if attempt == 0:
            messages.append({"role": "assistant", "content": last_raw})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "你刚才输出的内容不是完整闭合的 HTML 文档（缺少 <html> 或 </html>）。"
                        "请立即重新输出完整的单文件 HTML，必须以 <!DOCTYPE html> 开头并以 </html> 完整结尾，不要附带任何额外解释。"
                    ),
                }
            )

    raise RuntimeError("LLM 未能生成完整的单文件 HTML 文档（已重试 1 次）")


async def generate_role_text(
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 4096,
) -> str:
    """Generate clean Markdown strategy/analysis text for a team role."""
    if not settings.llm_api_key:
        topic_preview = (user_prompt or "").strip().splitlines()[0][:60]
        return (
            f"### 专家分析结论\n"
            f"- **围绕需求**：{topic_preview}\n"
            f"- **核心定位**：突出差异化卖点、高频使用场景与清晰利益锚点。\n"
            f"- **视觉建议**：保持 900×1200 竖版留白呼吸感，主副标题对比鲜明，控制单页信息密度。"
        )

    client = AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=120.0,
        max_retries=4,
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    response = None
    for conn_try in range(3):
        try:
            response = await client.chat.completions.create(
                model=settings.llm_model,
                messages=messages,  # type: ignore[arg-type]
                temperature=0.5,
                max_tokens=max_tokens,
            )
            break
        except APIConnectionError:
            if conn_try == 2:
                raise
            await asyncio.sleep(5.0)

    raw = (response.choices[0].message.content or "") if response else ""
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE).strip()
    return cleaned or "已完成阶段分析与策略梳理。"


def _build_mock_freeform_series_plan(
    user_prompt: str,
    canvas: dict[str, Any],
    deck_mode: bool = False,
) -> dict[str, Any]:
    """Offline fallback freeform series plan with distinct page archetypes."""
    topic = (user_prompt or "AI 效率指南").strip()[:28]
    count_match = re.search(r"(\d+)\s*[页张]", user_prompt or "")
    page_count = min(6, max(4, int(count_match.group(1)))) if count_match else 4
    if deck_mode:
        archetypes = [
            ("hero_statement", "非对称大标题封面 + 巨型字级与细线建筑网格 + 极简内联 SVG 徽记"),
            ("comparison_matrix", "左右对照矩阵：左侧现状痛点细线表 + 右侧方案分层架构 SVG"),
            ("kpi_band", "横向 KPI 数字冲击带（超大数字 + 基线刻度条 SVG）"),
            ("pipeline_flow", "横向三阶段 SVG 流程管路（节点圆环 + 箭头连接 + 阶段注释）"),
            ("closing_cta", "大字行动金句 + 细线时间刻度行动清单收尾"),
        ]
        pages: list[dict[str, Any]] = []
        for idx in range(1, page_count + 1):
            arch, idea = archetypes[(idx - 1) % len(archetypes)]
            pages.append(
                {
                    "page_no": idx,
                    "layout_archetype": arch,
                    "title": f"{topic}" if idx == 1 else f"核心章节 0{idx - 1}",
                    "subtitle": "从重复性人工操作到全链路自动化交付的降本增效实践。",
                    "body_points": [
                        "现状：多系统数据割裂，重复对账与手工排版占用大量工时",
                        "方案：数据接入层 + 智能体编排层 + 业务交付层三位一体",
                        "成效：人效提升 320%，物料成本下降 78%，交付周期缩短至 15 分钟",
                    ],
                    "visual_element_idea": idea,
                    "footer_cta": "DESIGN STUDIO ENGINE · CONFIDENTIAL",
                }
            )
        return {
            "series_dna": {
                "style_name": "深空科技发布会风",
                "palette": {
                    "background_hex": "#0B0F14",
                    "surface_hex": "#161B22",
                    "ink_primary_hex": "#F5F8FA",
                    "ink_secondary_hex": "#8A97A6",
                    "accent_hex": "#37E0B0",
                    "line_hex": "rgba(245, 248, 250, 0.16)",
                },
                "typography": "巨型无衬线标题 + 等宽数字 + 紧凑字距，正文克制的灰阶层级",
                "decoration_language": "1px 建筑细线网格、等宽坐标角标、极简内联 SVG 结构线框",
                "header_spec": "顶部左侧系列眉标 + 右侧等宽页码 01 / 05 + 1px 通栏细线",
                "footer_spec": "底部 1px 细线以上左侧品牌署名，右侧页码/保密标识",
            },
            "pages": pages,
        }
    archetypes = [
        ("asymmetric_editorial_cover", "极简杂志非对称封面 + 巨型刊号数字与细线框构图 + 几何日晷 SVG 徽记"),
        ("stepped_pipeline_diagram", "横向/阶梯式 SVG 节点管路流程图（输入→AI处理→输出）+ 边栏注释"),
        ("swiss_modular_comparison", "瑞士网格模块化对比分栏（传统耗时 vs AI 自动化前后对照表 + 标尺刻度 SVG）"),
        ("editorial_quote_checklist", "大字引言锚点 + 1px 细线编号实操清单 + 杂志刊尾互动栏"),
    ]
    pages: list[dict[str, Any]] = []
    for idx in range(1, page_count + 1):
        arch, idea = archetypes[(idx - 1) % len(archetypes)]
        pages.append(
            {
                "page_no": idx,
                "layout_archetype": arch if idx <= 4 else f"{arch}_v{idx}",
                "title": f"{topic}" if idx == 1 else f"核心场景 0{idx - 1}：提效关键动作",
                "subtitle": "把重复工作交给自动化流水线，释放个人专注力。",
                "body_points": [
                    f"场景痛点：围绕 {topic} 的高频重复耗时动作",
                    "实操做法：先定输出格式与约束，再让 AI 一次成稿",
                    "验收标准：人工只做最后 10% 关键把关",
                ],
                "visual_element_idea": idea,
                "footer_cta": "左滑继续阅读 →" if idx < page_count else "点赞收藏，评论区交流你的常用场景 ★",
            }
        )
    return {
        "series_dna": {
            "style_name": "暖白极简杂志刊物风",
            "palette": {
                "background_hex": "#F7F4EE",
                "surface_hex": "#EFE9DE",
                "ink_primary_hex": "#1B1917",
                "ink_secondary_hex": "#5C564E",
                "accent_hex": "#C84B31",
                "line_hex": "rgba(27, 25, 23, 0.16)",
            },
            "typography": "标题使用衬线刊物感字重与紧凑字距，正文无衬线清晰排版，统一 1px 建筑细线分割",
            "header_spec": "顶部左上角刊号眉标 + 右上角等宽页码 01 / 04 + 1px 通栏底线",
            "footer_spec": "底部 1px 细线以上左侧系列署名，右侧箭头/行动引导",
        },
        "pages": pages,
    }


async def generate_freeform_series_plan(
    system_prompt: str,
    user_prompt: str,
    canvas: dict[str, Any],
    current_plan: dict[str, Any] | None = None,
    feedback: str = "",
    deck_mode: bool = False,
    brand_prompt: str = "",
    attached_files: list[str] | None = None,
) -> dict[str, Any]:
    """Plan unified visual DNA (series_dna) and non-repetitive per-page layout archetypes."""
    if not settings.llm_api_key:
        return _build_mock_freeform_series_plan(user_prompt, canvas, deck_mode=deck_mode)

    width = int(canvas.get("width", 900))
    height = int(canvas.get("height", 1200))

    if deck_mode:
        director_rules = (
            "\n\n【16:9 发布会级自由演示文稿总控铁律（必须严格执行）】\n"
            f"1. 目标画布：{width}px × {height}px（横版 16:9 演示文稿，终端会导出为原生可编辑 PPTX）。\n"
            "2. `series_dna` 必须根据文档行业自动定调，**严禁套用默认商务蓝模板**：\n"
            "   先判断文档所属行业/气质，再从以下方向中选定一种并给出精确 HEX（不可每页乱变配色）：\n"
            "   - 深空科技：近黑 `#0B0F14` / 石墨 `#161B22` / 青绿荧光 `#37E0B0`；\n"
            "   - 暖白咨询：米白 `#F7F4EE` / 纸卡 `#EFE9DE` / 赭红 `#C2452D`；\n"
            "   - 墨森绿杂志：墨绿 `#12211A` / 苔绿 `#1E3A2B` / 香槟金 `#C9A227`；\n"
            "   - 金融黑金：纯黑 `#08090B` / 炭灰 `#15181D` / 香槟金 `#C8A96A`；\n"
            "   - 医疗/科研清透：冷白 `#F4F8FA` / 雾青 `#E3EEF1` / 医疗蓝绿 `#0E7C86`。\n"
            "   - `series_dna` 需包含：`style_name`、`palette`（background_hex/surface_hex/ink_primary_hex/ink_secondary_hex/accent_hex/line_hex）、"
            "`typography`、`decoration_language`、`header_spec`、`footer_spec`。\n"
            "3. **反撞版硬性铁律**：相邻两页绝不允许使用相同的 `layout_archetype`；整套必须覆盖封面、数据、流程/架构、对比或蓝图、收尾。\n"
            "   推荐交替使用（按内容自由选择，不要机械全套套用）：\n"
            "   - `hero_statement`：非对称大标题封面（巨型字级 + 细线建筑网格 + 极简 SVG 徽记或摄影主视觉，禁止堆卡片）；\n"
            "   - `kpi_band`：3~4 组超大数字 + ECharts 趋势图或基线刻度条的数据冲击页；\n"
            "   - `pipeline_flow`：横向或阶梯式 SVG 流程管路/架构分层图；\n"
            "   - `comparison_matrix`：左右对照矩阵或瑞士网格拆解（痛点 vs 方案、现状 vs 目标）；\n"
            "   - `blueprint_grid`：带 FIG.01 角标的技术蓝图/2×N 不等宽网格信息图；\n"
            "   - `closing_cta`：大字行动金句 + 细线时间刻度清单收尾。\n"
            "4. `visual_element_idea` 必须写清本页图表/连线细节：遇到真实数据增长趋势、占比分布或多维对比时，必须在 `body_points` 保留精确数值并在 `visual_element_idea` 明确指定使用 ECharts 柱状图/折线图/环形图。\n"
            f"5. {_IMAGE_SLOTS_PROTOCOL}\n"
            "   （注意：数据图表页优先用 ECharts 呈现，无需堆砌照片；仅在封面或产品/场景页视需要放 1~2 个 image_slots。）\n"
            "6. 只输出一个严格合法的 JSON 对象（禁止 Markdown 代码块或多余文字），格式如下：\n"
            '{\n'
            '  "series_dna": {"style_name": "...", "palette": {"background_hex": "...", "surface_hex": "...", "ink_primary_hex": "...", "ink_secondary_hex": "...", "accent_hex": "...", "line_hex": "..."}, "typography": "...", "decoration_language": "...", "header_spec": "...", "footer_spec": "..."},\n'
            '  "pages": [{"page_no": 1, "layout_archetype": "hero_statement", "title": "...", "subtitle": "...", "body_points": ["..."], "visual_element_idea": "...", "image_slots": [], "footer_cta": "..."}]\n'
            '}'
        )
    else:
        director_rules = (
        "\n\n【多页自由平面设计总控铁律（必须严格执行）】\n"
        f"1. 目标单页画布：{width}px × {height}px（竖版杂志/社媒多页系列）。\n"
        "2. `series_dna` 必须锁死整套图的统一视觉身份（不可每页乱变配色）：\n"
        "   - 明确 HEX 色板：`background_hex`、`surface_hex`、`ink_primary_hex`、`ink_secondary_hex`、`accent_hex`、`line_hex`；\n"
        "   - 明确字体层级与字距规范、纸感网格/标尺/细线等统一装饰语言、顶部页眉+页码（如 `01 / 04`）规范、底部品牌署名+引导栏规范。\n"
        "3. **反模板硬性铁律**：严禁把内页都设计成“顶部标题 + 3 个圆角白底阴影卡片”的手机 App UI 样式！\n"
        "   必须按每页内容特征分配截然不同的平面排版原型（`layout_archetype`），**相邻两页绝不允许使用相同的 `layout_archetype`**！\n"
        "   推荐交替使用的真实刊物/信息图原型（举例）：\n"
        "   - `asymmetric_editorial_cover`：非对称杂志封面（巨型衬线标题 + 纵横 1px 建筑标尺线 + 摄影视觉图或极简内联 SVG 徽记）；\n"
        "   - `horizontal_pipeline_flow`：横向或阶梯式流程管路信息图（用内联 SVG 绘制节点流转图 + 留白注释）；\n"
        "   - `split_contrast_matrix`：左右/前后对比分栏或模块化瑞士网格（如“过去 vs 现在”效率对比表、ECharts 数据图表）；\n"
        "   - `editorial_grid_blueprint`：2×2 不等宽瑞士网格或带工位编号（FIG.01 / FIG.02）的排版蓝图；\n"
        "   - `big_quote_and_colophon`：大字金句锚点 + 细线编号清单 + 杂志风互动收尾。\n"
        "4. 每页的 `visual_element_idea` 必须具体写出本页要绘制的内联 `<svg>` / ECharts 信息图/流程图/标尺/摄影融合细节。\n"
        f"5. {_IMAGE_SLOTS_PROTOCOL}\n"
        "6. 只输出一个严格合法的 JSON 对象（禁止 Markdown 代码块或多余文字），格式如下：\n"
        '{\n'
        '  "series_dna": {\n'
        '    "style_name": "...",\n'
        '    "palette": {"background_hex": "...", "surface_hex": "...", "ink_primary_hex": "...", "ink_secondary_hex": "...", "accent_hex": "...", "line_hex": "..."},\n'
        '    "typography": "...",\n'
        '    "decoration_language": "...",\n'
        '    "header_spec": "...",\n'
        '    "footer_spec": "..."\n'
        '  },\n'
        '  "pages": [\n'
        '    {\n'
        '      "page_no": 1,\n'
        '      "layout_archetype": "asymmetric_editorial_cover",\n'
        '      "title": "...",\n'
        '      "subtitle": "...",\n'
        '      "body_points": ["...", "..."],\n'
        '      "visual_element_idea": "...",\n'
        '      "image_slots": [],\n'
        '      "footer_cta": "..."\n'
        '    }\n'
        '  ]\n'
        '}'
    )

    full_system = f"{(system_prompt or '').strip()}{director_rules}"
    font_block = "\n\n" + get_font_prompt_catalog()
    brand_block = f"\n\n{brand_prompt.strip()}" if brand_prompt.strip() else ""
    attached_hint = ""
    if attached_files:
        attached_hint = "\n\n用户附带的本地图片文件：\n" + "\n".join(
            f"- file_index={i}: {Path(p).name}" for i, p in enumerate(attached_files)
        )
    full_system = f"{full_system}{font_block}{brand_block}"
    if current_plan and feedback:
        user_content = (
            "这是一次对【多页系列策划案】的整体修订请求，请在保持未要求修改内容连贯性的前提下，"
            "输出更新后的完整 JSON（series_dna + pages）：\n\n"
            f"【修改意见】\n{feedback}\n\n"
            f"【原始设计需求】\n{user_prompt}{attached_hint}\n\n"
            f"【当前策划案 JSON】\n{json.dumps(current_plan, ensure_ascii=False, indent=2)}"
        )
    else:
        if deck_mode:
            user_content = f"用户演示文稿需求：{user_prompt}{attached_hint}\n请先判断文档行业与气质，规划统一视觉 DNA 与逐页版式各不相同的大纲，只输出纯 JSON。"
        else:
            user_content = f"用户套图需求：{user_prompt}{attached_hint}\n请规划统一视觉 DNA 与各不相同的逐页版式大纲，只输出纯 JSON。"

    client = AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=60.0,
        max_retries=1,
    )
    messages: list[dict[str, str]] = [
        {"role": "system", "content": full_system},
        {"role": "user", "content": user_content},
    ]

    last_raw = ""
    for attempt in range(2):
        response = None
        for conn_try in range(2):
            try:
                response = await asyncio.wait_for(
                    client.chat.completions.create(
                        model=settings.llm_model,
                        messages=messages,  # type: ignore[arg-type]
                        temperature=0.45,
                        max_tokens=8192,
                    ),
                    timeout=65.0,
                )
                break
            except (APIConnectionError, asyncio.TimeoutError):
                if conn_try == 1:
                    raise
                await asyncio.sleep(3.0)
        last_raw = (response.choices[0].message.content or "") if response else ""
        cleaned = clean_json_text(last_raw)
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict) and isinstance(parsed.get("pages"), list) and parsed["pages"]:
                return parsed
            raise ValueError("JSON 缺少有效的 pages 列表")
        except (json.JSONDecodeError, ValueError) as exc:
            if attempt == 0:
                messages.append({"role": "assistant", "content": last_raw})
                messages.append(
                    {
                        "role": "user",
                        "content": f"JSON 格式校验失败（{exc}）。请只输出严格合法的单个 JSON 对象，包含 series_dna 与非空 pages 列表。",
                    }
                )
            else:
                raise RuntimeError(f"多页自由策划 JSON 解析失败：{exc}") from exc

    raise RuntimeError("Unexpected freeform series plan termination")


def _build_mock_freeform_page_html(
    page_spec: dict[str, Any],
    total_pages: int,
    canvas: dict[str, Any],
    current_html: str = "",
    fix_instructions: str = "",
    media_assets: dict[str, str] | None = None,
) -> str:
    if current_html and fix_instructions:
        return current_html
    w = int(canvas.get("width", 900))
    h = int(canvas.get("height", 1200))
    pno = int(page_spec.get("page_no", 1))
    arch = str(page_spec.get("layout_archetype", "editorial"))
    title = str(page_spec.get("title", "AI 提效场景"))
    subtitle = str(page_spec.get("subtitle", ""))
    points = page_spec.get("body_points") or []
    pts_html = "".join(f"<li>{pt}</li>" for pt in points[:4])
    media_html = ""
    if media_assets:
        first_uri = next(iter(media_assets.values()))
        media_html = (
            f'<div style="margin-top:18px;width:100%;height:{int(h * 0.28)}px;overflow:hidden;border-radius:12px;">'
            f'<img src="{first_uri}" alt="配图" style="width:100%;height:100%;object-fit:cover;display:block;" />'
            f"</div>"
        )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: {w}px; height: {h}px; overflow: hidden;
    font-family: "PingFang SC", "Microsoft YaHei", "Noto Sans SC", sans-serif;
    background: #F7F4EE; color: #1B1917;
  }}
  .page {{ width: {w}px; height: {h}px; padding: 60px; display: flex; flex-direction: column; justify-content: space-between; }}
  .head {{ display: flex; justify-content: space-between; border-bottom: 1px solid rgba(27,25,23,0.2); padding-bottom: 16px; font-size: 20px; letter-spacing: 0.08em; color: #5C564E; }}
  h1 {{ font-size: 62px; line-height: 1.18; font-weight: 900; margin: 20px 0; }}
  .sub {{ font-size: 26px; color: #5C564E; line-height: 1.5; }}
  ul {{ margin-top: 28px; list-style: none; border-top: 1px solid rgba(27,25,23,0.16); }}
  li {{ padding: 20px 0; border-bottom: 1px solid rgba(27,25,23,0.16); font-size: 24px; line-height: 1.45; }}
  .foot {{ border-top: 1px solid rgba(27,25,23,0.2); padding-top: 16px; display: flex; justify-content: space-between; font-size: 20px; color: #C84B31; font-weight: 700; }}
</style>
</head>
<body>
  <div class="page">
    <div class="head"><span>ISSUE · {arch.upper()}</span><span>{pno:02d} / {total_pages:02d}</span></div>
    <div>
      <h1>{title}</h1>
      <p class="sub">{subtitle}</p>
      {media_html}
      <ul>{pts_html}</ul>
    </div>
    <div class="foot"><span>@效率刊物</span><span>{page_spec.get("footer_cta", "左滑继续 →")}</span></div>
  </div>
</body>
</html>"""


async def generate_freeform_page_html(
    series_dna: str | dict[str, Any],
    page_spec: dict[str, Any],
    total_pages: int,
    canvas: dict[str, Any],
    current_html: str = "",
    fix_instructions: str = "",
    attached_files: list[str] | None = None,
    deck_mode: bool = False,
    brand_prompt: str = "",
    media_assets: dict[str, str] | None = None,
) -> str:
    """Generate or revise a bespoke standalone HTML+CSS+SVG page adhering to series_dna."""
    if not settings.llm_api_key:
        return _build_mock_freeform_page_html(
            page_spec=page_spec,
            total_pages=total_pages,
            canvas=canvas,
            current_html=current_html,
            fix_instructions=fix_instructions,
            media_assets=media_assets,
        )

    width = int(canvas.get("width", 900))
    height = int(canvas.get("height", 1200))
    page_no = int(page_spec.get("page_no", 1))
    dna_text = (
        json.dumps(series_dna, ensure_ascii=False, indent=2)
        if isinstance(series_dna, dict)
        else str(series_dna)
    )
    spec_text = json.dumps(page_spec, ensure_ascii=False, indent=2)

    system_prompt = (
        "你是一位屡获国际平面设计大奖（Swiss Typographic / Editorial Monograph）的出版物艺术总监与前端视觉工程师。\n"
        "你的任务是：严格遵守整套系列的【SERIES VISUAL DNA】，并为当前单页的【PAGE SPEC（含 layout_archetype 与 visual_element_idea）】现场编写像素级定制的单文件 HTML + CSS + 内联 SVG 代码。\n\n"
        "【反模板化 & 商业美学核心要求】\n"
        "1. 绝对禁止千篇一律的“圆角白底阴影卡片列表（border-radius:20px + box-shadow 堆叠 3 个框）”廉价 App 感！\n"
        "2. 请多使用印刷出版物的高级几何语言：1px 细分割线、编号角标（01 / FIG.A）、瑞士网格系统（CSS Grid）、非对称大留白、锐利直角或极小倒角容器、反白/撞色文字标签、以及与主题强相关的**简洁内联 `<svg>` 信息图/流程图/对比标尺/架构线框图**。\n"
        "3. 同一套系列内必须保持统一：严格使用 `series_dna` 定义的背景底色、墨色、强调色 HEX 值、页眉页码位置（例如右上角 `"
        f"{page_no:02d} / {total_pages:02d}"
        "`）和底部署名栏位置。\n\n"
        "【硬性技术铁律（必须 100% 遵守）】\n"
        f"1. 画布尺寸严格锁定：`html, body` 与最外层主容器必须设置 `width: {width}px; height: {height}px; margin: 0; padding: 0; overflow: hidden; box-sizing: border-box;`。\n"
        "2. 严禁任何外部网络资源（禁止 http/https 外链图片、Google Fonts、CDN 脚本；仅可使用传入的本地 `file:///` 配图与引擎自动注入的离线 `data-echarts-option`）；所有纹理装饰与结构图形只用纯 CSS 与内联 `<svg>`；严禁使用全屏 SVG `<filter>` / `feTurbulence`。\n"
        "3. 中文字体回退链：标题可根据杂志感叠加本地衬线栈，所有字体声明末尾必须包含 `\"PingFang SC\", \"Microsoft YaHei\", \"Noto Sans SC\", sans-serif`。\n"
        "4. 四周安全内边距必须 ≥ 48px（建议 56px~64px），所有正文与图形必须稳稳落在画布内部，严禁内容溢出底边或左右被裁切，前背景保持高对比度。\n"
        "5. 代码精炼紧凑（约 140~240 行），确保一次完整闭合，只输出以 `<!DOCTYPE html>` 开头、`</html>` 结尾的纯 HTML 代码。\n\n"
        f"{_ECHARTS_FREEFORM_RULES}"
    )

    if deck_mode:
        system_prompt = (
            system_prompt
            + "\n\n【PPT 双层混合导出专属铁律（最高优先级，违反即失败）】\n"
            "1. 本页会被拆成【无字底图】+【原生可编辑文本框】两层叠加导出到 PowerPoint。因此：\n"
            "   - 所有用户需要后期编辑的文字（标题、副标题、图表大标题、核心结论要点、KPI 大数字与单位、页眉页码、页脚品牌）"
            "      必须写在标准 HTML 文本标签中（h1/h2/h3/h4/p/li/span/div/strong/em），且必须是**真实文本节点**；\n"
            "   - **严禁**把任何页面标题或核心结论画进 `<svg>`（非 ECharts 的普通 SVG 内文字会被丢弃）；\n"
            "   - **严禁**用 CSS `content: \"...\"` 伪元素或 `background-image` 呈现可编辑文字，这些无法被提取；\n"
            "   - 装饰性超大水印数字/背景重复文字可以保留在底图中，但必须加上 `data-ppt-bg=\"true\"` 属性；\n"
            "   - 文字不要使用 `text-shadow`、`mix-blend-mode`、渐变文字描字等会影响可读性的特殊效果。\n"
            "2. 所有配图 `<img>`、架构分层、流程箭头、刻度条、以及 `[data-echarts-option]` 商业图表均属于高清底图层："
            "   双层剥离时会自动跳过 `[data-echarts-option]` 内部坐标轴与数据标签，完整留在无字底图中，不会产生碎片文本框；"
            "   请将图表大标题与商业结论文字写在图表容器**外部**的 HTML 文本标签中，以便在 PPT 里原生编辑。\n"
            "3. 每个文本块必须是独立的块级容器（如每张 KPI 卡的数字单独一个 div、标签单独一个 div），"
            "   不要把多个不相关的短句塞进同一个容器，否则会被合并成一个文本框。\n"
            "4. 字号与坐标会被 1:1 换算（1 CSS px = 0.75 pt），因此请用真实像素字号（如 96px 大标题、20px 正文），"
            "   不要用 `vw/vh/rem/em` 等相对单位，也不要依赖 `transform: scale` 缩放字体。\n"
            "5. 文本容器必须留出至少 6px 的额外行高余量，禁止把文字紧贴容器边缘，避免 PowerPoint 字体差异导致折行溢出。"
        )

    font_block = "\n\n" + get_font_prompt_catalog()
    brand_block = f"\n\n{brand_prompt.strip()}" if brand_prompt.strip() else ""
    system_prompt = f"{system_prompt}{font_block}{brand_block}"

    attachment_hint = _format_media_assets_prompt(media_assets)
    if attached_files and not media_assets:
        placeholders = ", ".join(f"{{{{ATTACHED_IMAGE_{i}}}}}" for i in range(len(attached_files)))
        attachment_hint += f"\n可用本地图片占位符：`{placeholders}`。"

    use_surgical_patch = bool(current_html and fix_instructions and not _is_full_rewrite_request(fix_instructions))
    if current_html and fix_instructions:
        if use_surgical_patch:
            system_prompt = f"{system_prompt}{_SURGICAL_PATCH_PROTOCOL}"
            user_content = (
                f"请基于下面第 {page_no}/{total_pages} 页的现有 HTML 代码，严格按照【修改/质检修正指令】输出 "
                "`{\"mode\": \"patch\", \"patches\": [{\"old\": \"...\", \"new\": \"...\"}]}` 精准补丁 JSON"
                "（严禁触碰未提及的 SVG 节点、页眉页脚与无关样式）：\n\n"
                f"【修改/质检修正指令】\n{fix_instructions}\n\n"
                f"【SERIES VISUAL DNA】\n{dna_text}\n\n"
                f"【PAGE SPEC（第 {page_no} / {total_pages} 页）】\n{spec_text}{attachment_hint}\n\n"
                f"【当前 HTML 代码】\n```html\n{current_html}\n```"
            )
        else:
            user_content = (
                f"请基于下面第 {page_no}/{total_pages} 页的现有 HTML 代码，严格按照【修改/质检修正指令】进行精准修正，"
                "保持 SERIES VISUAL DNA 配色与整体出版物美感，解决溢出/重叠/布局问题，输出完整单文件 HTML：\n\n"
                f"【修改/质检修正指令】\n{fix_instructions}\n\n"
                f"【SERIES VISUAL DNA】\n{dna_text}\n\n"
                f"【PAGE SPEC（第 {page_no} / {total_pages} 页）】\n{spec_text}{attachment_hint}\n\n"
                f"【当前 HTML 代码】\n```html\n{current_html}\n```"
            )
    else:
        user_content = (
            f"请为多页系列设计中的 **第 {page_no} 页（共 {total_pages} 页）** 编写定制化平面视觉 HTML 代码。\n\n"
            f"【目标画布尺寸】{width}px × {height}px\n\n"
            f"【SERIES VISUAL DNA（整套图必须严格一致）】\n{dna_text}\n\n"
            f"【本页内容与版式原型 PAGE SPEC】\n{spec_text}{attachment_hint}\n\n"
            "请特别落实本页 `layout_archetype` 与 `visual_element_idea`（如本页含趋势/占比/对比数据请用 `data-echarts-option` 绘制精确 ECharts 图表，其余信息图用干净精致的内联 SVG 和平面网格呈现；如有本地配图请真实嵌入 `<img>`；不要套用圆角白卡列表），直接输出完整 HTML。"
        )

    client = AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=95.0,
        max_retries=1,
    )
    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]

    last_raw = ""
    for attempt in range(2):
        response = None
        for conn_try in range(2):
            try:
                response = await asyncio.wait_for(
                    client.chat.completions.create(
                        model=settings.llm_model,
                        messages=messages,  # type: ignore[arg-type]
                        temperature=0.5,
                        max_tokens=8192,
                    ),
                    timeout=95.0,
                )
                break
            except (APIConnectionError, asyncio.TimeoutError):
                if conn_try == 1:
                    raise
                await asyncio.sleep(3.0)
        last_raw = (response.choices[0].message.content or "") if response else ""
        if current_html and fix_instructions:
            resolved_html = _try_resolve_surgical_html_response(last_raw, current_html)
            if resolved_html:
                return resolved_html
            if attempt == 0:
                logger.warning("Page surgical patch missed; falling back to full HTML rewrite on retry.")
                messages.append({"role": "assistant", "content": last_raw})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "刚才的补丁未能匹配原 HTML。请直接输出以 <!DOCTYPE html> 开头并以 </html> 结尾的完整单文件 HTML，"
                            "务必保持未修改的 SVG 与页脚代码原封不动。"
                        ),
                    }
                )
                continue

        html_code = clean_html_text(last_raw)
        if "<html" in html_code.lower() and "</html>" in html_code.lower():
            return html_code
        if attempt == 0:
            messages.append({"role": "assistant", "content": last_raw})
            messages.append(
                {
                    "role": "user",
                    "content": "刚才输出的 HTML 未完整闭合（缺少 <html> 或 </html>）。请立即输出以 <!DOCTYPE html> 开头并以 </html> 结尾的完整单文件 HTML。",
                }
            )

    raise RuntimeError(f"第 {page_no} 页自由 HTML 生成失败（未闭合）")


def _build_mock_batch_master_template(
    user_prompt: str,
    canvas: dict[str, Any],
    text_columns: list[str],
    has_row_image: bool,
) -> dict[str, Any]:
    """Build deterministic unified series_dna and HTML master template for batch rows."""
    w = int(canvas.get("width", 900))
    h = int(canvas.get("height", 1200))
    cols = list(text_columns) or ["title"]
    main_col = cols[0]
    sub_col = cols[1] if len(cols) > 1 else ""
    extra_cols = cols[2:]

    sub_html = f'<p class="sub">{{{{{sub_col}}}}}</p>' if sub_col else ""
    extra_html = "".join(
        f'<div class="meta-item"><span class="meta-k">{c.upper()}</span><span class="meta-v">{{{{{c}}}}}</span></div>'
        for c in extra_cols[:4]
    )
    img_block = (
        '<div class="photo-box"><img src="{{ROW_IMAGE}}" alt="商品配图" style="width:100%;height:100%;object-fit:cover;display:block;" /></div>'
        if has_row_image
        else ""
    )

    master_html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: {w}px; height: {h}px; overflow: hidden;
    font-family: "PingFang SC", "Microsoft YaHei", "Noto Sans SC", sans-serif;
    background: linear-gradient(155deg, #F7F4EE 0%, #ECE4D5 100%);
    color: #1F1B17;
  }}
  .canvas {{ width: {w}px; height: {h}px; padding: 60px; display: flex; flex-direction: column; justify-content: space-between; }}
  .head {{ display: flex; justify-content: space-between; border-bottom: 1px solid rgba(31,27,23,0.2); padding-bottom: 14px; font-size: 18px; letter-spacing: 0.12em; color: #7C5A3C; font-weight: 700; }}
  .hero {{ display: flex; flex-direction: column; gap: 18px; }}
  h1 {{ font-size: 62px; line-height: 1.18; font-weight: 900; }}
  .sub {{ font-size: 26px; line-height: 1.45; color: #5C5346; }}
  .photo-box {{ width: 100%; height: {int(h * 0.38)}px; border-radius: 16px; overflow: hidden; border: 1px solid rgba(31,27,23,0.12); background: #FFFFFF; }}
  .meta-grid {{ display: grid; grid-template-columns: repeat(2, 1fr); gap: 14px; border-top: 1px solid rgba(31,27,23,0.18); padding-top: 20px; }}
  .meta-item {{ display: flex; flex-direction: column; gap: 6px; padding: 14px 16px; background: rgba(255,255,255,0.68); border: 1px solid rgba(31,27,23,0.12); }}
  .meta-k {{ font-size: 14px; letter-spacing: 0.1em; color: #8C6D4F; font-weight: 700; }}
  .meta-v {{ font-size: 26px; font-weight: 800; color: #C2452D; }}
  .foot {{ border-top: 1px solid rgba(31,27,23,0.2); padding-top: 14px; display: flex; justify-content: space-between; font-size: 18px; color: #5C5346; }}
</style>
</head>
<body>
  <div class="canvas">
    <div class="head"><span>BATCH SERIES · {{{{ROW_NO}}}}</span><span>DESIGN STUDIO ENGINE</span></div>
    <div class="hero">
      <h1>{{{{{main_col}}}}}</h1>
      {sub_html}
      {img_block}
    </div>
    <div class="meta-grid">{extra_html}</div>
    <div class="foot"><span>{(user_prompt or "批量视觉系列")[:28]}</span><span>#{{{{ROW_NO}}}}</span></div>
  </div>
</body>
</html>"""
    return {
        "series_dna": {
            "style_name": "暖白刊物批量视觉母版",
            "palette": {
                "background_hex": "#F7F4EE",
                "surface_hex": "#ECE4D5",
                "ink_primary_hex": "#1F1B17",
                "ink_secondary_hex": "#5C5346",
                "accent_hex": "#C2452D",
                "line_hex": "rgba(31, 27, 23, 0.18)",
            },
            "typography": "统一衬线/黑体层级 + 等宽编号角标 + 1px 建筑细线",
        },
        "master_html": master_html,
    }


async def generate_batch_master_template(
    system_prompt: str,
    user_prompt: str,
    canvas: dict[str, Any],
    text_columns: list[str],
    sample_row: dict[str, str],
    has_row_image: bool,
    brand_prompt: str = "",
) -> dict[str, Any]:
    """Generate a unified series_dna and placeholder-driven HTML master template from row 1."""
    if not settings.llm_api_key:
        return _build_mock_batch_master_template(user_prompt, canvas, text_columns, has_row_image)

    width = int(canvas.get("width", 900))
    height = int(canvas.get("height", 1200))
    placeholders = ", ".join(f"{{{{{col}}}}}" for col in text_columns)
    image_rule = (
        "\n- 当前表格包含图片列，请务必在视觉焦点区放入 `<img src=\"{{ROW_IMAGE}}\" alt=\"配图\" style=\"width:100%;height:100%;object-fit:cover;display:block;\" />`（容器需设固定高度与 `overflow:hidden;`）。"
        if has_row_image
        else "\n- 当前表格无本地图片列，请用精致纯 CSS 渐变/微网格与内联 `<svg>` 几何图标构建高质感视觉层次。"
    )

    full_system = (
        f"{(system_prompt or '').strip()}\n\n"
        "【表格批量母版锁定铁律（必须 100% 遵守）】\n"
        f"1. 画布尺寸严格锁定：`html, body` 与主容器设置 `width: {width}px; height: {height}px; margin: 0; padding: 0; overflow: hidden; box-sizing: border-box;`，四周安全内边距 ≥ 48px。\n"
        "2. **严禁**将第 1 行示例文本写死进 HTML！所有变量字段必须用精确占位符替换：\n"
        f"   - 必须完整使用的字段占位符：{placeholders}\n"
        "   - 可选序号角标占位符：`{{ROW_NO}}`（如 `01 / 03`）"
        f"{image_rule}\n"
        "3. 为兼容多行文字长度差异，正文/标题容器设置合理的 `line-height` 与 `overflow-wrap: break-word;`。\n"
        "4. 严禁任何外部 CDN/http 图片与 Google Fonts；严禁全屏 SVG `<filter>`。\n"
        f"{get_font_prompt_catalog()}"
        f"{(chr(10) + chr(10) + brand_prompt.strip()) if brand_prompt.strip() else ''}\n\n"
        "请只输出一个严格合法的 JSON 对象（禁止 Markdown 代码块外包裹废话），结构如下：\n"
        '{"series_dna": {"style_name": "...", "palette": {"background_hex": "...", "surface_hex": "...", "ink_primary_hex": "...", "ink_secondary_hex": "...", "accent_hex": "...", "line_hex": "..."}, "typography": "...", "decoration_language": "...", "header_spec": "...", "footer_spec": "..."}, "master_html": "<!DOCTYPE html>...</html>"}'
    )
    user_content = (
        f"【用户整批风格与排版需求】\n{user_prompt}\n\n"
        f"【目标画布】{width}px × {height}px\n"
        f"【表格文本列与可用占位符】{placeholders}\n"
        f"【第 1 行示例数据（仅用于判断字数体量与版式比例，HTML 内必须保留 {{列名}} 占位符）】\n"
        f"{json.dumps({k: sample_row.get(k, '') for k in text_columns}, ensure_ascii=False, indent=2)}\n\n"
        "请输出包含统一 `series_dna` 与占位符版 `master_html` 的纯 JSON。"
    )

    client = AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=95.0,
        max_retries=2,
    )
    messages: list[dict[str, str]] = [
        {"role": "system", "content": full_system},
        {"role": "user", "content": user_content},
    ]

    last_raw = ""
    for attempt in range(2):
        response = None
        for conn_try in range(2):
            try:
                response = await asyncio.wait_for(
                    client.chat.completions.create(
                        model=settings.llm_model,
                        messages=messages,  # type: ignore[arg-type]
                        temperature=0.45,
                        max_tokens=12288,
                    ),
                    timeout=95.0,
                )
                break
            except (APIConnectionError, asyncio.TimeoutError):
                if conn_try == 1:
                    raise
                await asyncio.sleep(3.0)
        last_raw = (response.choices[0].message.content or "") if response else ""
        cleaned = clean_json_text(last_raw)
        try:
            parsed = json.loads(cleaned)
            master_html = clean_html_text(str(parsed.get("master_html") or ""))
            if "<html" in master_html.lower() and "</html>" in master_html.lower():
                return {
                    "series_dna": parsed.get("series_dna") or {},
                    "master_html": master_html,
                }
            raise ValueError("master_html 未完整闭合")
        except (json.JSONDecodeError, ValueError) as exc:
            if attempt == 0:
                messages.append({"role": "assistant", "content": last_raw})
                messages.append(
                    {
                        "role": "user",
                        "content": f"解析失败（{exc}）。请只输出严格合法的 JSON，含 series_dna 与完整闭合 <!DOCTYPE html>...</html> 的 master_html。",
                    }
                )
            else:
                logger.warning("批量母版 LLM 生成失败，回退确定性母版：%s", exc)
                return _build_mock_batch_master_template(user_prompt, canvas, text_columns, has_row_image)

    return _build_mock_batch_master_template(user_prompt, canvas, text_columns, has_row_image)
