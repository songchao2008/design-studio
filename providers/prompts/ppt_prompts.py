"""Hybrid 16:9 PPT outline planning and dual-layer native export prompt rules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from providers.prompts.freeform_prompts import IMAGE_SLOTS_PROTOCOL, VISUAL_NOISE_REDUCTION_PPT_RULES
from renderers.font_manager import get_font_prompt_catalog


def get_ppt_deck_iron_rules() -> str:
    """Return strict dual-layer separation rules for hybrid_freeform PPT slides."""
    return (
        "\n\n【PPT 双层混合导出专属铁律（最高优先级，违反即失败）】\n"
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
        "4. 字号与坐标会被 1:1 换算（1 CSS px = 0.75 pt），因此请用真实像素字号（如 72px~96px 大标题、18px~22px 正文），"
        "   不要用 `vw/vh/rem/em` 等相对单位，也不要依赖 `transform: scale` 缩放字体。\n"
        "5. 文本容器必须留出至少 6px 的额外行高余量，禁止把文字紧贴容器边缘，避免 PowerPoint 字体差异导致折行溢出。\n\n"
        f"{VISUAL_NOISE_REDUCTION_PPT_RULES}"
    )


def build_ppt_series_plan_messages(
    system_prompt: str,
    user_prompt: str,
    canvas: dict[str, Any],
    current_plan: dict[str, Any] | None = None,
    feedback: str = "",
    brand_prompt: str = "",
    attached_files: list[str] | None = None,
) -> list[dict[str, str]]:
    """Build system + user messages for 16:9 hybrid freeform PPT deck planning."""
    width = int(canvas.get("width", 1280))
    height = int(canvas.get("height", 720))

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
        "   - `blueprint_grid`：2×N 不等宽瑞士网格信息图（结构分明，禁止堆砌额外 `FIG.xx` 或冗长英文装饰标签）；\n"
        "   - `closing_cta`：大字行动金句 + 细线时间刻度清单收尾。\n"
        "4. `visual_element_idea` 必须写清本页图表/连线细节：遇到真实数据增长趋势、占比分布或多维对比时，必须在 `body_points` 保留精确数值并在 `visual_element_idea` 明确指定使用 ECharts 柱状图/折线图/环形图。\n"
        f"5. {IMAGE_SLOTS_PROTOCOL}\n"
        "   （注意：数据图表页优先用 ECharts 呈现，无需堆砌照片；仅在封面或产品/场景页视需要放 1~2 个 image_slots。）\n"
        f"6. {VISUAL_NOISE_REDUCTION_PPT_RULES}\n"
        "7. 只输出一个严格合法的 JSON 对象（禁止 Markdown 代码块或多余文字），格式如下：\n"
        '{\n'
        '  "series_dna": {"style_name": "...", "palette": {"background_hex": "...", "surface_hex": "...", "ink_primary_hex": "...", "ink_secondary_hex": "...", "accent_hex": "...", "line_hex": "..."}, "typography": "...", "decoration_language": "...", "header_spec": "...", "footer_spec": "..."},\n'
        '  "pages": [{"page_no": 1, "layout_archetype": "hero_statement", "title": "...", "subtitle": "...", "body_points": ["..."], "visual_element_idea": "...", "image_slots": [], "footer_cta": "..."}]\n'
        '}'
    )

    full_system = f"{(system_prompt or '').strip()}{director_rules}"
    font_block = "\n\n" + get_font_prompt_catalog()
    brand_block = f"\n\n{brand_prompt.strip()}" if brand_prompt.strip() else ""
    full_system = f"{full_system}{font_block}{brand_block}"
    attached_hint = ""
    if attached_files:
        attached_hint = "\n\n用户附带的本地图片文件：\n" + "\n".join(
            f"- file_index={i}: {Path(p).name}" for i, p in enumerate(attached_files)
        )

    if current_plan and feedback:
        user_content = (
            "这是一次对【多页系列策划案】的整体修订请求，请在保持未要求修改内容连贯性的前提下，"
            "输出更新后的完整 JSON（series_dna + pages）：\n\n"
            f"【修改意见】\n{feedback}\n\n"
            f"【原始设计需求】\n{user_prompt}{attached_hint}\n\n"
            f"【当前策划案 JSON】\n{json.dumps(current_plan, ensure_ascii=False, indent=2)}"
        )
    else:
        user_content = f"用户演示文稿需求：{user_prompt}{attached_hint}\n请先判断文档行业与气质，规划统一视觉 DNA 与逐页版式各不相同的大纲，只输出纯 JSON。"

    return [
        {"role": "system", "content": full_system},
        {"role": "user", "content": user_content},
    ]
