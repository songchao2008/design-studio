"""Repurpose & batch CSV/Excel master template prompt builders."""

from __future__ import annotations

import json
from typing import Any

from providers.prompts.freeform_prompts import (
    LAYOUT_COLLISION_IRON_RULES,
    VISUAL_NOISE_REDUCTION_POSTER_RULES,
)
from renderers.font_manager import get_font_prompt_catalog


def build_repurpose_prompt(
    fmt_label: str,
    width: int,
    height: int,
    layout_hint: str,
    copy_context: str,
) -> str:
    """Assemble an aspect-ratio restructuring prompt locked to source copy and DNA."""
    ratio = width / max(1, height)
    vertical_density_rule = ""
    if ratio < 0.7 or "9_16" in fmt_label.lower() or "douyin" in fmt_label.lower():
        vertical_density_rule = (
            "\n\n【9:16 竖屏封面密度与视觉冲击力铁律】\n"
            "- 适当放大主标题字号与价格视觉锚点（让核心卖点与价格在手机信息流缩略图中一眼清晰）；\n"
            "- 合理分配上（眉标+主副标题）、中（高质感主视觉与卖点）、下（醒目价格/CTA+安全页脚）三段空间，严禁上下出现大片空洞留白导致画面稀疏不够醒目。"
        )
    return (
        f"【多端尺寸裂变重构任务（目标画幅 {width}×{height} · {fmt_label}）】\n"
        f"{layout_hint}{vertical_density_rule}\n\n"
        f"{VISUAL_NOISE_REDUCTION_POSTER_RULES}\n\n"
        f"{LAYOUT_COLLISION_IRON_RULES}\n\n"
        f"【必须锁定的原作品核心文案与品牌内容】\n{copy_context}\n\n"
        "硬性约束：严禁更改原主题文案与品牌配色风格，保持字体调性与视觉 DNA 统一，按新画幅比例重新布局确保文字清晰无溢出、无碰撞。"
    )


def build_batch_master_messages(
    system_prompt: str,
    user_prompt: str,
    canvas: dict[str, Any],
    text_columns: list[str],
    sample_row: dict[str, str],
    has_row_image: bool,
    brand_prompt: str = "",
) -> list[dict[str, str]]:
    """Build system + user messages for unified series_dna & placeholder HTML master template."""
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
        "   - 可选序号角标占位符：`{{ROW_NO}}`（仅当版式需要时使用，禁止额外编造表格与 Brand Kit 之外的英文装饰短语/副标）"
        f"{image_rule}\n"
        "3. **长标题防截断与多行兼容铁律**：\n"
        "   - 为兼容 5 字短标题与 22+ 字长标题（如带礼盒/规格括号的商品全称），商品标题容器**严禁使用 `text-overflow: ellipsis`、`-webkit-line-clamp` 或单行/双行 `overflow: hidden` 截断**，避免切掉规格信息！\n"
        "   - 请设置合理的 `line-height` 与 `overflow-wrap: break-word;`，预留最多 3 行空间（或使用适中字号如 `44px~52px` 兼顾大字醒目与长标题完整展示），确保超长标题完整显示且不压到副标题/胶囊标签。\n"
        "4. **现价与划线原价间距铁律**：现价与划线原价之间必须保留清晰的水平间距（如外层使用 `display: inline-flex; align-items: baseline; gap: 12px;` 或为划线原价设置 `margin-left: 12px;`），严禁紧贴挤在一起。\n"
        "5. 严禁任何外部 CDN/http 图片与 Google Fonts；严禁全屏 SVG `<filter>`。\n"
        f"{VISUAL_NOISE_REDUCTION_POSTER_RULES}\n"
        f"{LAYOUT_COLLISION_IRON_RULES}\n"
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
    return [
        {"role": "system", "content": full_system},
        {"role": "user", "content": user_content},
    ]
