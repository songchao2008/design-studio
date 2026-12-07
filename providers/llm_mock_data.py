"""Offline mock JSON, mock HTML, and theme-override helpers for LLMProvider fallback."""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any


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


def detect_theme_override(text: str) -> dict[str, Any] | None:
    """Detect color theme hints from Chinese prompt or revision text."""
    for keywords, theme in _MOCK_THEMES:
        if any(kw in text for kw in keywords):
            return deepcopy(theme)
    return None


def extract_quoted_or_clause(text: str, prefixes: tuple[str, ...]) -> str | None:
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


def build_mock_initial_design(preset: dict[str, Any], instruction: str) -> dict[str, Any]:
    """Generate a polished mock Design JSON tailored to preset_id and instruction."""
    preset_id = preset["id"]
    topic = instruction.strip().rstrip("。.!！")
    short_topic = topic if len(topic) <= 18 else topic[:16] + "…"
    theme_override = detect_theme_override(instruction)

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


def build_mock_revision_design(
    preset: dict[str, Any],
    instruction: str,
    current_design: dict[str, Any],
) -> dict[str, Any]:
    """Apply localized mock edits onto current_design while preserving untouched fields."""
    updated = deepcopy(current_design) if current_design else build_mock_initial_design(preset, instruction)

    new_title = extract_quoted_or_clause(
        instruction,
        ("主标题改为", "主标题改成", "主标题换为", "标题改为", "标题改成", "把主标题改为", "把主标题改成", "把标题改为", "把标题改成"),
    )
    if isinstance(updated.get("pages"), list) and updated["pages"]:
        first_page = updated["pages"][0]
        if isinstance(first_page, dict):
            if new_title:
                first_page["title"] = new_title
            new_sub = extract_quoted_or_clause(
                instruction,
                ("副标题改为", "副标题改成", "把副标题改为", "把副标题改成"),
            )
            if new_sub:
                first_page["subtitle"] = new_sub
        theme_override = detect_theme_override(instruction)
        if theme_override:
            updated["theme"] = deep_merge(updated.get("theme", {}), theme_override)
        return updated

    if new_title:
        updated["title"] = new_title
        if "highlight_word" in updated:
            updated["highlight_word"] = new_title[-4:] if len(new_title) >= 4 else new_title

    new_subtitle = extract_quoted_or_clause(
        instruction,
        ("副标题改为", "副标题改成", "把副标题改为", "把副标题改成"),
    )
    if new_subtitle:
        updated["subtitle"] = new_subtitle

    theme_override = detect_theme_override(instruction)
    if theme_override:
        updated["theme"] = deep_merge(updated.get("theme", {}), theme_override)
    elif not new_title and not new_subtitle:
        updated["subtitle"] = f"{updated.get('subtitle', '')}（已按要求微调：{instruction.strip()[:24]}）"

    return updated


def build_mock_media_plan(
    user_prompt: str,
    canvas: dict[str, Any],
    attached_files: list[str] | None = None,
) -> dict[str, Any]:
    """Offline heuristic image_slots plan for standalone freeform designs."""
    photo_keywords = (
        "咖啡", "手冲", "拿铁", "美式", "茶", "奶茶", "美食", "烘焙", "甜品", "蛋糕",
        "餐饮", "美妆", "护肤", "香水", "口红", "旅行", "风景", "酒店", "民宿", "摄影",
        "实拍", "新品", "产品", "包装", "礼盒", "杯", "瓶", "探店", "穿搭",
    )
    w = int(canvas.get("width", 900))
    h = int(canvas.get("height", 1200))
    default_ratio = "16:9" if w > h * 1.2 else ("1:1" if abs(w - h) < 120 else "3:4")
    wants_cutout = any(k in (user_prompt or "") for k in ("抠图", "透明底", "去背景", "白底", "商品主体"))

    slots: list[dict[str, Any]] = []
    if attached_files:
        for idx in range(min(2, len(attached_files))):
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
    elif any(kw in (user_prompt or "") for kw in photo_keywords) and not any(
        neg in (user_prompt or "") for neg in ("纯矢量", "不要摄影图", "纯文字")
    ):
        slots.append(
            {
                "slot_id": "hero_photo",
                "source": "ai_generate",
                "prompt": f"{user_prompt.strip()[:120]}，高端商业静物摄影构图，柔和自然光影，画面干净有呼吸感，no text, no watermark",
                "aspect_ratio": default_ratio,
                "cutout": False,
            }
        )
    return {"visual_direction": "freeform_media", "image_slots": slots}


def build_mock_freeform_html(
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


def build_mock_role_text(user_prompt: str) -> str:
    """Offline fallback Markdown analysis text for a team/video director role."""
    topic_preview = (user_prompt or "").strip().splitlines()[0][:60]
    return (
        f"### 专家分析结论\n"
        f"- **围绕需求**：{topic_preview}\n"
        f"- **核心定位**：突出差异化卖点、高频使用场景与清晰利益锚点。\n"
        f"- **视觉建议**：保持 900×1200 竖版留白呼吸感，主副标题对比鲜明，控制单页信息密度。"
    )


def build_mock_freeform_series_plan(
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
    pages = []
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


def build_mock_freeform_page_html(
    page_spec: dict[str, Any],
    total_pages: int,
    canvas: dict[str, Any],
    current_html: str = "",
    fix_instructions: str = "",
    media_assets: dict[str, str] | None = None,
) -> str:
    """Offline fallback single page HTML inside a multi-page suite."""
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


def build_mock_batch_master_template(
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
