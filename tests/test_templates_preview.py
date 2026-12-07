"""Offline automated verification for all 7 new templates, multi-style routing, and VLM patch support."""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.config import settings
from core.critic import _sanitize_patch
from core.orchestrator import PresetRegistry, resolve_template_name
from core.server import app
from renderers.html_renderer import HTMLRenderer


def _create_mock_product_png(path: Path) -> Path:
    """Create a realistic-looking transparent studio product PNG for ecom_detail_01 preview."""
    img = Image.new("RGBA", (720, 720), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Matte insulated bottle silhouette
    draw.rounded_rectangle([240, 120, 480, 620], radius=48, fill=(24, 34, 56, 255))
    draw.rounded_rectangle([272, 68, 448, 134], radius=20, fill=(203, 213, 225, 255))
    draw.rounded_rectangle([240, 220, 480, 244], radius=0, fill=(56, 189, 248, 255))
    draw.rounded_rectangle([285, 300, 435, 450], radius=22, fill=(255, 255, 255, 230))
    draw.ellipse([325, 340, 395, 410], fill=(29, 78, 216, 255))
    img.save(path, format="PNG")
    return path


async def run_verification() -> None:
    registry = PresetRegistry()
    renderer = HTMLRenderer()

    # 1. Verify GET /presets matches all YAML presets on disk (>= 20)
    client = TestClient(app)
    resp = client.get("/presets")
    assert resp.status_code == 200
    presets_payload = resp.json()
    presets_list = presets_payload["presets"]
    preset_ids = {p["id"] for p in presets_list}
    expected_ids = {
        "social_xhs_cover",
        "ecom_product_hero",
        "office_ppt_beautify",
        "marketing_promo_poster",
        "ecom_selling_points",
        "social_info_card",
    }
    assert expected_ids.issubset(preset_ids), f"Missing presets: {expected_ids - preset_ids}"
    yaml_presets_count = len(list((PROJECT_ROOT / "presets").glob("*.yaml")))
    assert len(presets_list) == yaml_presets_count and len(presets_list) >= 20, (
        f"Expected {yaml_presets_count} (>= 20) presets, got {len(presets_list)}: {preset_ids}"
    )
    print(f"[1/4] GET /presets 验证通过：共 {len(presets_list)} 个预设 -> {sorted(preset_ids)}")

    # 2. Verify multi-template style_key routing and fallback
    xhs_preset = registry.get_preset("social_xhs_cover")
    ppt_preset = registry.get_preset("office_ppt_beautify")
    assert xhs_preset is not None and ppt_preset is not None

    assert resolve_template_name(xhs_preset, {"style_key": "editorial"}) == "xhs_editorial_02.html"
    assert resolve_template_name(xhs_preset, {"style_key": "cyber"}) == "xhs_cyber_03.html"
    assert resolve_template_name(xhs_preset, {"style_key": "impact"}) == "xhs_impact_04.html"
    assert resolve_template_name(xhs_preset, {"style_key": "unknown_style"}) == "xhs_cover_01.html"
    assert resolve_template_name(ppt_preset, {"style_key": "data"}) == "ppt_data_02.html"
    assert resolve_template_name(ppt_preset, {}) == "ppt_slide_01.html"
    print("[2/4] 多模板 style_key 路由与 default 回退验证通过")

    # 3. Verify VLM _sanitize_patch + title_size / subtitle_size CSS injection
    current = {"title": "旧标题", "subtitle": "旧副标题"}
    sanitized = _sanitize_patch(
        {
            "title": "新标题",
            "title_size": 96,
            "subtitle_size": 36,
            "hallucinated_field": "should_drop",
        },
        current,
    )
    assert sanitized == {"title": "新标题", "title_size": 96, "subtitle_size": 36}
    html_out = renderer.render_html(
        xhs_preset,
        {"style_key": "editorial", "title": "测试字号生效", "title_size": 96, "subtitle_size": 36},
    )
    assert "font-size: 96px;" in html_out and "font-size: 36px;" in html_out
    print("[3/4] VLM patch 过滤与 title_size/subtitle_size 模板注入验证通过")

    # 4. Render all 7 new templates with rich Chinese Mock Design JSON
    promo_preset = registry.get_preset("marketing_promo_poster")
    ecom_detail_preset = registry.get_preset("ecom_selling_points")
    info_card_preset = registry.get_preset("social_info_card")
    assert promo_preset and ecom_detail_preset and info_card_preset

    mock_product = Path(tempfile.gettempdir()) / "preview_mock_product.png"
    _create_mock_product_png(mock_product)

    jobs = [
        (
            "xhs_editorial_02",
            xhs_preset,
            {
                "style_key": "editorial",
                "eyebrow": "ISSUE NO. 28 · 深度美学专栏",
                "title": "少即是多\n高级感排版的底层秩序",
                "highlight_word": "底层秩序",
                "subtitle": "克制的字体层级与呼吸感留白，让内容本身成为最强的视觉锚点",
                "badges": ["杂志刊号风", "衬线大标题", "克制留白"],
                "callout_card": {
                    "kicker": "主编导读",
                    "body": "去掉多余装饰噪点，用清晰的版面比例建立第一眼信任感。",
                    "cta": "收藏细读",
                },
                "footer_tag": "@平面美学研究所 · 第 28 期",
                "title_size": 78,
                "subtitle_size": 30,
            },
            None,
        ),
        (
            "xhs_cyber_03",
            xhs_preset,
            {
                "style_key": "cyber",
                "eyebrow": "AGENT ENGINE // V2.0",
                "title": "一人公司如何用\nAI 重构生产流水线",
                "highlight_word": "生产流水线",
                "subtitle": "从选题策划、图像渲染到质检闭环，全链路自动化提效 10 倍",
                "badges": ["暗黑科技感", "多模态质检", "零代码复用"],
                "callout_card": {
                    "kicker": "架构核心摘要",
                    "body": "大模型只输出结构化 JSON，确定性渲染交由无头浏览器像素级完成。",
                    "cta": "查看架构",
                },
                "footer_tag": "@CYBER LAB · AI 工程笔记",
                "title_size": 78,
                "subtitle_size": 30,
            },
            None,
        ),
        (
            "xhs_impact_04",
            xhs_preset,
            {
                "style_key": "impact",
                "eyebrow": "避坑实测 · 强烈建议先存",
                "title": "别再手改排版了\n这3步直接出商业大图",
                "highlight_word": "商业大图",
                "subtitle": "告别生图文字乱码与反复返工，打工人每天多留出 2 小时",
                "badges": ["零错字率", "一键改版", "高清2倍图"],
                "callout_card": {
                    "kicker": "核心省时秘密",
                    "body": "同一套设计只需一句修改指令，保留原上下文秒出 v2 新配色。",
                    "cta": "立刻收藏",
                },
                "footer_tag": "点击主页看完整实战教程",
                "title_size": 88,
                "subtitle_size": 32,
            },
            None,
        ),
        (
            "promo_poster_01",
            promo_preset,
            {
                "style_key": "default",
                "eyebrow": "2026 双十二年度盛典",
                "urgency_badge": "限时 48 小时",
                "title": "全年会员权益\n年度巅峰直降",
                "subtitle": "官方补贴叠加限时礼券，全年最低门槛仅限本次盛典周期",
                "offer_anchor": {
                    "label": "盛典限时到手价",
                    "main_value": "¥299",
                    "unit": "/年",
                    "original_value": "日常年卡价 ¥699",
                    "sub_note": "前 300 名下单再赠价值 ¥199 专属模板扩展包",
                },
                "benefits": [
                    {"tag": "权益 01", "title": "全场半价", "desc": "官方直降立省 400 元无需凑单"},
                    {"tag": "权益 02", "title": "商用授权", "desc": "全套模板可免费用于商业投放"},
                    {"tag": "权益 03", "title": "全年更新", "desc": "每月新增 10+ 爆款主题模版"},
                ],
                "deadline": "活动截止：2026 年 12 月 12 日 24:00",
                "cta_text": "立即锁定年卡优惠 →",
                "footer_note": "Design Studio 官方会员中心 · 退换无忧价保全年",
                "title_size": 86,
                "subtitle_size": 32,
            },
            None,
        ),
        (
            "ecom_detail_01",
            ecom_detail_preset,
            {
                "style_key": "default",
                "eyebrow": "PRECISION CRAFT · 匠心结构解析",
                "spec_highlight": "LAB TESTED · 食品级认证",
                "title": "五层真空锁温结构\n全天候守护每一口鲜醇",
                "subtitle": "医用级 316L 内胆搭配微米级陶瓷覆层，耐酸碱不串味更易清洗",
                "spec_cards": [
                    {"metric": "316L", "title": "医用级不锈钢", "desc": "无惧咖啡茶饮酸碱腐蚀，长久如新"},
                    {"metric": "24H", "title": "长效锁温锁冷", "desc": "双层镀铜真空隔热，冬暖夏冰"},
                    {"metric": "185g", "title": "羽量便携机身", "desc": "轻量一体成型，单手握持轻松随行"},
                ],
                "trust_badges": ["SGS 安全检测合格", "365 天只换不修", "顺丰冷链极速发货"],
                "title_size": 72,
                "subtitle_size": 30,
            },
            mock_product,
        ),
        (
            "info_card_01",
            info_card_preset,
            {
                "style_key": "default",
                "eyebrow": "职场效率清单 · BRIEFING CARD",
                "page_badge": "01 / 实战总结",
                "title": "高产出团队都在用的\n4 条 AI 视觉协作铁律",
                "subtitle": "把不稳定的人肉摸索，变成可复用、可质检的标准化流程",
                "points": [
                    {"tag": "定约束", "title": "用结构化 Schema 约束输出", "desc": "明确字数区间与字段职责，彻底消除自由发挥导致的溢出"},
                    {"tag": "分职责", "title": "策划交给模型，像素交给代码", "desc": "生图模型只出氛围背景，中文文本交由浏览器矢量排版"},
                    {"tag": "建预设", "title": "按场景沉淀 YAML 配置库", "desc": "小红书、电商主图、PPT 各归其位，新人也能一键出图"},
                    {"tag": "设闭环", "title": "VLM 审图后自动局部微调", "desc": "上线前先机器排查对比度与拥挤度，大幅降低返工成本"},
                ],
                "summary_box": {
                    "label": "今日核心金句",
                    "quote": "真正拉开十倍效率差的不是单次灵感，而是把经验固化成流水线的能力。",
                },
                "footer_tag": "@效率架构笔记 · 建议收藏转发给团队",
                "title_size": 64,
                "subtitle_size": 28,
            },
            None,
        ),
        (
            "ppt_data_02",
            ppt_preset,
            {
                "style_key": "data",
                "section_index": "02 / PERFORMANCE METRICS",
                "eyebrow": "2026 Q4 商业视觉中台效能复盘",
                "title": "视觉素材产能提升 3.2 倍\n关键渠道点击率平均增长 186%",
                "subtitle": "基于 1,200+ 条线上投放样本实测，确定性排版与多轮质检显著拉升内容转化 ROI。",
                "key_metrics": [
                    {"value": "+186", "unit": "%", "label": "封面点击率增幅", "note": "对比传统人工设计组实测提升"},
                    {"value": "3.2", "unit": "x", "label": "单日视觉交付人效", "note": "单图端到端生产压缩至 40 秒内"},
                    {"value": "99.4", "unit": "%", "label": "质检一次通过率", "note": "浏览器矢量排版实现文字零错字"},
                ],
                "conclusion": "Q1 战略建议：将全品牌自媒体矩阵与电商上新流程全面接入本视觉中台，释放 70% 重复排版人力。",
                "presenter": "商业增长与设计效能中心 · 季度经营汇报",
                "title_size": 62,
                "subtitle_size": 26,
            },
            None,
        ),
    ]

    print("[4/4] 渲染 7 套新增模板预览图...")
    results: list[tuple[str, Path, int, tuple[int, int]]] = []
    try:
        for tpl_name, preset, design, product_img in jobs:
            out_path = (settings.outputs_dir / f"preview_{tpl_name}.png").resolve()
            await renderer.render_to_png(
                preset=preset,
                design_json=design,
                output_path=out_path,
                product_image_path=product_img,
            )
            size = out_path.stat().st_size
            assert size > 20 * 1024, f"{out_path} too small: {size}"
            with Image.open(out_path) as im:
                im.verify()
            with Image.open(out_path) as im2:
                dims = im2.size
            results.append((tpl_name, out_path, size, dims))
            print(f"      -> {out_path.name}: {size} bytes, dims={dims}")
    finally:
        mock_product.unlink(missing_ok=True)

    assert len(results) == 7
    print("\nALL_7_TEMPLATE_PREVIEWS_PASSED")


if __name__ == "__main__":
    asyncio.run(run_verification())
