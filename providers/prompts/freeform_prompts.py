"""Freeform HTML, media mixing, ECharts rules, surgical patch, and carousel prompt builders."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from renderers.font_manager import get_font_prompt_catalog

SURGICAL_PATCH_PROTOCOL = (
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

IMAGE_SLOTS_PROTOCOL = """
【图文混排配图槽位规划规则（image_slots，每页最多 1~2 个）】
每个配图槽位 JSON 字段规范：
{"slot_id": "hero_photo", "source": "user_file | ai_generate", "prompt": "无文字的高质感摄影提示词（与当前主题/series_dna 色调一致）", "aspect_ratio": "16:9 | 3:4 | 1:1", "cutout": false}
决策铁律：
1. 若用户已传入实物/产品/场景图片：优先安排 `"source": "user_file"`（可附 `"file_index": 0`）；如属于产品主图/贴纸叠层等需透明主体融入画布的场景，设 `"cutout": true`（引擎会自动用 rembg 抠除背景）。
2. 若用户未传图片、但主题/本页强依赖摄影氛围与质感（如咖啡、茶饮、美食、烘焙、美妆护肤、旅行风景、实体产品、生活方式封面），主动声明 1 个 `"source": "ai_generate"` 槽位，编写**绝对无文字、无水印、构图简洁留白**的高质感摄影提示词，`aspect_ratio` 从 `"16:9" / "3:4" / "1:1"` 中选最贴合画布与构图区域的尺寸。
3. 纯数据图表页、纯流程架构页或极简纯文字海报可省略 `image_slots` 或设为 `[]`。
""".strip()

LAYOUT_COLLISION_IRON_RULES = """
【排版防撞与安全区铁律（必须 100% 遵守，违者直接判废）】
1. 图文分栏防撞：采用左右或不对称图文混排时，必须优先使用 CSS Grid / Flex 明确划分文字区与配图区的安全边界（设置明确列宽、gap 与 `min-width: 0`），严禁文字容器溢出侵入旁边图片区域；若使用 `position: absolute` 放置配图或装饰元素，必须确保其 `z-index` 与边界不会遮挡任何文字（刻意做在深色渐变蒙层内的图文叠加除外）。
2. 水印与竖排装饰字安全区：
   - 卡片内若使用大号编号水印（如 `01 / 02 / 03`），必须通过 `padding-right`（至少 `52px`）或独立栏位与左侧标题彻底隔离，或移至卡片顶部独立成行，严禁文字变长（如 6~8 字）时与水印发生交叉或重叠；
   - 侧边竖排装饰字必须严格限制高度范围（仅限主视觉区侧边），禁止向下延伸穿过底部卡片或页脚区。
3. 页脚安全留白：主体内容区（含底部卖点卡片、价格标签卡等）与底部页脚分割线/页脚文字之间，必须保留至少 `24px~32px` 的清晰呼吸间距，严禁卡片底边紧贴页脚线。
4. 线条与表格防裁切：所有装饰性 SVG 折线/斜线与水平分割线必须与文字区块严格隔离（留足上下间距），严禁任何线条从文字中部横穿；表格左侧若带彩色竖条或边框，首列单元格（含 `01~04` 编号）必须留足 `padding-left >= 14px`，严禁数字左半边被裁切。
""".strip()

VISUAL_NOISE_REDUCTION_POSTER_RULES = """
【商业视觉降噪与字号底线铁律（海报 / 社媒 / 电商主图，必须 100% 遵守）】
1. 最小字号底线：正文、卖点与标签字号**不得小于 `22px`**（主标题建议 `56px~96px`，价格或核心数字 `40px~64px`），严禁生成 `10px~16px` 的细碎小字。
2. 严禁擅自脑补装饰文字与扩写废话：
   - 除 Brand Kit 自身携带的品牌名/口号外，**严禁自行编造**用户未要求的英文眉标（如 `AUTUMN LIMITED`、`SELECTION`）、装饰印章小字或侧边竖排装饰语；
   - 用户给出的短卖点（如 `0糖桂花蜜`、`12小时低温慢萃`）直接原词呈现，**严禁自行扩写成两行小字解释**；
   - 整张海报/电商主图的文字层级控制在 **3 级以内**（主标题/价格 + 核心卖点/副标题 + 极简品牌信息），把画面留白与视觉重心让给主标题和核心主体。
""".strip()

VISUAL_NOISE_REDUCTION_PPT_RULES = """
【商业视觉降噪与字号底线铁律（16:9 汇报 PPT，必须 100% 遵守）】
1. 最小字号底线：16:9 汇报 PPT（1280px 宽画布）正文与卡片说明**不得小于 `16px`**，页脚与图表辅助说明不小于 `13px`，严禁出现 `10px~12px` 的极小注释字。
2. 克制装饰性英文与冗余编号：除 Brand Kit 自身携带的品牌名/口号或用户原文明确要求的术语外，减少非必要的英文眉标（如冗余英文副标/装饰短语）与 `FIG.xx` 编号水印，禁止自行扩写多余小字解释，保持汇报页面干净利落。
""".strip()

ECHARTS_FREEFORM_RULES = """
【离线 ECharts 真实数据图表铁律（遇到增长趋势 / 占比分布 / 多维对比数据优先使用）】
1. 当需求或页面数据包含具体数值序列（如季度营收 Q1~Q4、同比增长、市场占比饼环图、多维对比柱状/折线图）时，**必须优先使用 ECharts 容器**渲染真实精确图表，不要手写简陋 SVG 柱条或假数据：
   `<div class="chart-box" style="width: 100%; height: 340px;" data-echarts-option='{"animation":false,"backgroundColor":"transparent",...}'></div>`
2. 严禁引入外部 CDN 脚本或手写 `<script src="...echarts...">`；引擎检测到 `data-echarts-option` 会自动离线注入本地 `echarts.min.js`（`renderer: 'svg'`）完成无动画 2x 高清渲染。
3. 属性写作铁律：
   - 外层用单引号 `data-echarts-option='...'`，内部必须是严格合法 JSON（双引号键名和字符串，严禁注释/尾部逗号/JS 函数 formatter）；
   - 必须显式设置 `"animation": false` 与 `"backgroundColor": "transparent"`；
   - 容器元素必须拥有明确的 CSS 像素宽度与高度（如 `width: 100%; height: 320px;`），避免高度塌陷；
   - `color`、坐标轴线 `splitLine.lineStyle.color`、坐标轴/标签文字 `color` 必须严格对齐当前配色 / `series_dna` HEX 色值；
   - 请通过 `grid` 留足上下左右边距（如 `left: 56, right: 24, top: 38, bottom: 36`），并开启系列数值标签让阅读一目了然；
   - **双系列组合图防叠字铁律**：若同一张图同时包含柱状图与折线图，严禁两个系列同时使用 `position: "top"` 导致数字重叠！必须错开位置：柱状图设 `label: { "show": true, "position": "insideTop", "color": "#FFFFFF" }`（或置于柱体内部），折线图设 `label: { "show": true, "position": "top", "distance": 8 }`。
""".strip()


def is_full_rewrite_request(fix_instructions: str) -> bool:
    """Return True when fix_instructions explicitly asks to discard the current design."""
    text = (fix_instructions or "").strip()
    rewrite_keywords = ("彻底推翻", "推翻重做", "完全重做", "重新设计整页", "更换整套风格", "换整套配色体系")
    return any(kw in text for kw in rewrite_keywords)


def format_media_assets_prompt(media_assets: dict[str, str] | None) -> str:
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


def build_plan_freeform_media_messages(
    user_prompt: str,
    canvas: dict[str, Any],
    attached_files: list[str] | None = None,
    brand_prompt: str = "",
) -> list[dict[str, str]]:
    """Build system + user messages for single-canvas photography/image_slots planning."""
    w = int(canvas.get("width", 900))
    h = int(canvas.get("height", 1200))
    default_ratio = "16:9" if w > h * 1.2 else ("1:1" if abs(w - h) < 120 else "3:4")
    has_files = bool(attached_files)

    files_summary = (
        "用户上传了以下本地图片文件（可作为 user_file 使用）：\n"
        + "\n".join(f"- file_index={i}: {Path(p).name}" for i, p in enumerate(attached_files or []))
        if has_files
        else "用户未上传任何本地图片文件。"
    )
    brand_block = f"\n\n{brand_prompt.strip()}" if brand_prompt.strip() else ""
    system_prompt = (
        "你是一位商业视觉创意总监，负责判断是否需要在自由排版画布中嵌入实拍图或 AI 摄影配图。\n"
        f"{IMAGE_SLOTS_PROTOCOL}{brand_block}\n\n"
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
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]


def build_freeform_html_messages(
    system_prompt: str,
    user_prompt: str,
    canvas: dict[str, Any],
    style_dna: str = "",
    current_html: str = "",
    fix_instructions: str = "",
    attached_files: list[str] | None = None,
    brand_prompt: str = "",
    media_assets: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """Build system + user messages for single-file freeform HTML generation or surgical repair."""
    width = int(canvas.get("width", 900))
    height = int(canvas.get("height", 1200))

    is_ppt_single = (width >= 1200 and height <= 800 and any(k in f"{system_prompt} {user_prompt}".upper() for k in ("PPT", "汇报", "路演", "战略")))
    noise_rules = VISUAL_NOISE_REDUCTION_PPT_RULES if is_ppt_single else VISUAL_NOISE_REDUCTION_POSTER_RULES

    iron_rules = (
        f"\n\n【硬性商业设计铁律（必须 100% 遵守）】\n"
        f"1. 画布尺寸严格锁定：`html, body` 必须设置 `width: {width}px; height: {height}px; margin: 0; padding: 0; overflow: hidden; box-sizing: border-box;`，外层主容器也使用 `width: {width}px; height: {height}px; overflow: hidden;`。\n"
        f"2. 严禁任何外部网络资源：绝对禁止 `<link href='http...'>`、`@import url(...)`、`https://...` 图片、Google Fonts 或外部 CDN 脚本（仅可使用系统/传入的本地 `file:///` 配图与引擎自动注入的离线 `data-echarts-option`）。所有背景纹饰、网格与图标使用纯 CSS 与简洁内联 `<svg>`；严禁全屏 SVG `<filter>` / `feTurbulence`（会导致无头浏览器 2x 渲染内存溢出）。\n"
        f"3. 中文字体回退链：全局字体必须以 `\"PingFang SC\", \"Microsoft YaHei\", \"Noto Sans SC\", sans-serif` 为兜底；若是东方古典/杂志/书法意境，可优先指定本地衬线/书法字体栈如 `\"Songti SC\", \"STSong\", \"KaiTi\", \"FangSong\", \"SimSun\", \"PingFang SC\", \"Microsoft YaHei\", \"Noto Sans SC\", sans-serif`。\n"
        f"4. 安全留白与对比度：画布四周安全内边距必须 ≥ 48px（建议 56px~72px），严禁文字贴边或被裁切；前景文字与背景之间必须有高对比度。\n"
        f"5. 若用户要求竖排书法感文字，可使用 `writing-mode: vertical-rl; letter-spacing: 0.14em;` 并给足容器高度避免换行溢出（用户未要求时严禁擅自添加侧边竖排装饰字）。\n"
        f"6. 代码精简原则：保持单文件 HTML 结构精炼紧凑（约 150~260 行），SVG 使用简洁优雅的贝塞尔曲线与几何图形，严禁堆砌上百个冗余坐标点或冗长注释，确保一次完整闭合输出。\n"
        f"7. 只输出完整可独立渲染的单文件 HTML 代码（以 `<!DOCTYPE html>` 开头、`</html>` 结尾），不要附带任何解释性文字。\n\n"
        f"{noise_rules}\n\n"
        f"{LAYOUT_COLLISION_IRON_RULES}\n\n"
        f"{ECHARTS_FREEFORM_RULES}"
    )

    attachment_hint = format_media_assets_prompt(media_assets)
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
    use_surgical_patch = bool(current_html and fix_instructions and not is_full_rewrite_request(fix_instructions))

    if current_html and fix_instructions:
        style_block = f"\n\n【需保持的视觉 DNA 风格规范】\n{style_dna}" if style_dna else ""
        if use_surgical_patch:
            full_system = f"{full_system}{SURGICAL_PATCH_PROTOCOL}"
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

    return [
        {"role": "system", "content": full_system},
        {"role": "user", "content": user_content},
    ]


def build_carousel_plan_messages(
    system_prompt: str,
    user_prompt: str,
    canvas: dict[str, Any],
    current_plan: dict[str, Any] | None = None,
    feedback: str = "",
    brand_prompt: str = "",
    attached_files: list[str] | None = None,
) -> list[dict[str, str]]:
    """Build system + user messages for multi-page editorial carousel planning."""
    width = int(canvas.get("width", 900))
    height = int(canvas.get("height", 1200))
    director_rules = (
        "\n\n【多页自由平面设计总控铁律（必须严格执行）】\n"
        f"1. 目标单页画布：{width}px × {height}px（竖版杂志/社媒多页系列）。\n"
        "2. `series_dna` 必须锁死整套图的统一视觉身份（不可每页乱变配色）：\n"
        "   - 明确 HEX 色板：`background_hex`、`surface_hex`、`ink_primary_hex`、`ink_secondary_hex`、`accent_hex`、`line_hex`；\n"
        "   - 明确字体层级与字距规范、1px 细分割线等极简结构语言、顶部页码（如 `01 / 04`）与极简底部品牌署名规范（严禁脑补装饰性英文眉标、标尺小字或扩写解释文案）。\n"
        "3. **反模板硬性铁律**：严禁把内页都设计成“顶部标题 + 3 个圆角白底阴影卡片”的手机 App UI 样式！\n"
        "   必须按每页内容特征分配截然不同的平面排版原型（`layout_archetype`），**相邻两页绝不允许使用相同的 `layout_archetype`**！\n"
        "   推荐交替使用的真实刊物/信息图原型（举例）：\n"
        "   - `asymmetric_editorial_cover`：非对称杂志封面（巨型衬线标题 + 1px 结构线 + 摄影视觉图或极简内联 SVG 徽记）；\n"
        "   - `horizontal_pipeline_flow`：横向或阶梯式流程管路信息图（用内联 SVG 绘制节点流转图 + 精炼要点）；\n"
        "   - `split_contrast_matrix`：左右/前后对比分栏或模块化瑞士网格（如“过去 vs 现在”效率对比表、ECharts 数据图表）；\n"
        "   - `editorial_grid_blueprint`：2×2 不等宽瑞士网格或分栏编号（01 / 02）的排版蓝图（禁止堆砌额外英文装饰小字）；\n"
        "   - `big_quote_and_colophon`：大字金句锚点 + 细线编号清单 + 简洁互动收尾。\n"
        f"4. 每页的 `visual_element_idea` 必须具体写出本页要绘制的内联 `<svg>` / ECharts 信息图/流程图/摄影融合细节，并严格控制文字层级 ≤ 3 级、正文/卖点字号 ≥ 22px。\n"
        f"5. {IMAGE_SLOTS_PROTOCOL}\n"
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
        user_content = f"用户套图需求：{user_prompt}{attached_hint}\n请规划统一视觉 DNA 与各不相同的逐页版式大纲，只输出纯 JSON。"

    return [
        {"role": "system", "content": full_system},
        {"role": "user", "content": user_content},
    ]


def build_freeform_page_html_messages(
    series_dna: str | dict[str, Any],
    page_spec: dict[str, Any],
    total_pages: int,
    canvas: dict[str, Any],
    extra_deck_rules: str = "",
    current_html: str = "",
    fix_instructions: str = "",
    attached_files: list[str] | None = None,
    brand_prompt: str = "",
    media_assets: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """Build system + user messages for single-page bespoke HTML within a series."""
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
        "2. 请多使用印刷出版物的高级几何语言：1px 细分割线、瑞士网格系统（CSS Grid）、充足留白、锐利直角或极小倒角容器、以及与主题强相关的**简洁内联 `<svg>` 信息图/流程图/架构线框图**（克制使用非必要的英文装饰标签、印章小字或冗余编号角标）。\n"
        "3. 同一套系列内必须保持统一：严格使用 `series_dna` 定义的背景底色、墨色、强调色 HEX 值、页眉页码位置（例如右上角 `"
        f"{page_no:02d} / {total_pages:02d}"
        "`）和底部署名栏位置。\n\n"
        "【硬性技术铁律（必须 100% 遵守）】\n"
        f"1. 画布尺寸严格锁定：`html, body` 与最外层主容器必须设置 `width: {width}px; height: {height}px; margin: 0; padding: 0; overflow: hidden; box-sizing: border-box;`。\n"
        "2. 严禁任何外部网络资源（禁止 http/https 外链图片、Google Fonts、CDN 脚本；仅可使用传入的本地 `file:///` 配图与引擎自动注入的离线 `data-echarts-option`）；所有纹理装饰与结构图形只用纯 CSS 与内联 `<svg>`；严禁使用全屏 SVG `<filter>` / `feTurbulence`。\n"
        "3. 中文字体回退链：标题可根据杂志感叠加本地衬线栈，所有字体声明末尾必须包含 `\"PingFang SC\", \"Microsoft YaHei\", \"Noto Sans SC\", sans-serif`。\n"
        "4. 四周安全内边距必须 ≥ 48px（建议 56px~64px），所有正文与图形必须稳稳落在画布内部，严禁内容溢出底边或左右被裁切，前背景保持高对比度。\n"
        "5. 代码精炼紧凑（约 140~240 行），确保一次完整闭合，只输出以 `<!DOCTYPE html>` 开头、`</html>` 结尾的纯 HTML 代码。\n\n"
        f"{LAYOUT_COLLISION_IRON_RULES}\n\n"
        f"{ECHARTS_FREEFORM_RULES}"
    )

    if extra_deck_rules:
        system_prompt = f"{system_prompt}{extra_deck_rules}"
    else:
        system_prompt = f"{system_prompt}\n\n{VISUAL_NOISE_REDUCTION_POSTER_RULES}"

    font_block = "\n\n" + get_font_prompt_catalog()
    brand_block = f"\n\n{brand_prompt.strip()}" if brand_prompt.strip() else ""
    system_prompt = f"{system_prompt}{font_block}{brand_block}"

    attachment_hint = format_media_assets_prompt(media_assets)
    if attached_files and not media_assets:
        placeholders = ", ".join(f"{{{{ATTACHED_IMAGE_{i}}}}}" for i in range(len(attached_files)))
        attachment_hint += f"\n可用本地图片占位符：`{placeholders}`。"

    use_surgical_patch = bool(current_html and fix_instructions and not is_full_rewrite_request(fix_instructions))
    if current_html and fix_instructions:
        if use_surgical_patch:
            system_prompt = f"{system_prompt}{SURGICAL_PATCH_PROTOCOL}"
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

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]
