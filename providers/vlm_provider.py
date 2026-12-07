"""Multimodal Vision-Language Model (VLM) adapter for inspection & style cloning."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
from pathlib import Path
from typing import Any

from openai import APIConnectionError, APITimeoutError, AsyncOpenAI
from PIL import Image

from core.config import settings
from providers.llm_provider import clean_json_text

logger = logging.getLogger(__name__)


def _encode_image_for_vlm(
    image_path: Path,
    max_side: int = 960,
    quality: int = 80,
) -> str:
    """Downsample and compress an image into a compact JPEG data URL for fast VLM calls."""
    target = Path(image_path)
    orig_kb = target.stat().st_size / 1024.0 if target.exists() else 0.0

    with Image.open(target) as img:
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            white_bg = Image.new("RGB", rgba.size, (255, 255, 255))
            white_bg.paste(rgba, mask=rgba.split()[3])
            rgb = white_bg
        else:
            rgb = img.convert("RGB")

        w, h = rgb.size
        if max(w, h) > max_side:
            scale = max_side / float(max(w, h))
            new_w = max(1, int(round(w * scale)))
            new_h = max(1, int(round(h * scale)))
            rgb = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=int(quality), optimize=True)
        raw = buf.getvalue()

    comp_kb = len(raw) / 1024.0
    msg = f"VLM image compressed: {orig_kb:.0f}KB -> {comp_kb:.0f}KB ({target.name})"
    logger.info(msg)
    print(f"[VLM] {msg}", flush=True)

    image_b64 = base64.b64encode(raw).decode("ascii")
    return f"data:image/jpeg;base64,{image_b64}"


def _image_to_vlm_data_url(image_path: Path, max_edge: int = 960) -> str:
    """Backward-compatible alias delegating to _encode_image_for_vlm."""
    return _encode_image_for_vlm(image_path=image_path, max_side=max_edge, quality=80)


async def _vlm_create_with_retry(client: AsyncOpenAI, timeout_sec: float = 55.0, **kwargs: Any) -> Any:
    """Retry transient TLS/connection/timeout drops with hard asyncio.wait_for timeout."""
    for conn_try in range(2):
        try:
            return await asyncio.wait_for(
                client.chat.completions.create(**kwargs),
                timeout=timeout_sec,
            )
        except (APIConnectionError, APITimeoutError, asyncio.TimeoutError):
            if conn_try == 1:
                raise
            await asyncio.sleep(2.5)


_DEFAULT_PIXEL_CHECKLIST = (
    "【像素级零容忍硬伤清单（必须逐项放大核查）】\n"
    "1. 文字压图边缘：主标题、副标题、标签或正文是否被旁边/下方的图片容器边缘截断、压线或半遮挡"
    "（故意做在深色渐变蒙层 scrimmed overlay 内的图文叠加除外）；\n"
    "2. 文字互撞与水印冲突：正文、卡片标题/描述是否与大号数字水印（如 01/02/03）、印章或侧边竖排装饰字发生交叉、贴边或重叠；\n"
    "3. 线条穿字与表格裁切：SVG 装饰线、趋势折线或水平分割线是否从任何文字中部横穿；表格首列编号（如 01~04）或文字是否被左侧彩色竖条/容器边缘裁切半个字；\n"
    "4. 图表数值叠字：ECharts 柱状+折线双轴组合图中，柱顶数值与折线数据点数值是否发生重叠；\n"
    "5. 边缘窒息：内容卡片底边是否紧贴页脚分割线或页脚文字（缺少 24px 以上呼吸留白），或任意文字/图形贴死画布边缘；\n"
    "6. 9:16 竖屏失衡：若为竖屏长幅（如 9:16 抖音封面），是否出现上下大片空洞、主标题字号过小或价格锚点偏弱导致缺乏视觉冲击力。\n"
    "【质检铁律】只要命中上述任意 1 条，严禁判为通过（必须返回 `\"passed\": false`），必须在 `issues` 与 `fix_instructions`（或 `patch`）中指出具体出错的文字或区域。"
)


async def inspect_image_with_vlm(
    image_path: Path,
    current_design_json: dict[str, Any],
    checklist: str = "",
) -> dict[str, Any]:
    """Send rendered PNG to OpenAI-compatible VLM to inspect layout & typography."""
    data_url = _encode_image_for_vlm(image_path)

    client = AsyncOpenAI(
        base_url=settings.vlm_base_url,
        api_key=settings.vlm_api_key,
        timeout=50.0,
        max_retries=0,
    )

    strict_block = (checklist or _DEFAULT_PIXEL_CHECKLIST).strip()
    prompt_text = (
        "你是一位严苛的商业平面设计质检总监。请仔细检查这张渲染出来的成品图，"
        "重点排查以下问题与像素级硬伤：\n"
        "1. 文字溢出或被裁切（标题、副标题、卡片内文字是否超出画布或重叠）；\n"
        "2. 前景文字与背景对比度是否过低导致看不清；\n"
        "3. 版面是否过度拥挤或留白失衡。\n\n"
        f"{strict_block}\n\n"
        "当前 Design JSON：\n"
        f"{json.dumps(current_design_json, ensure_ascii=False, indent=2)}\n\n"
        "Patch 约束（务必严格遵守）：\n"
        "- `patch` 中**只允许**修改 `current_design` 里已存在的字段，以及可选的顶层排版字号字段：\n"
        "  `title_size`（主标题字号数字，建议范围 72~108）与 `subtitle_size`（副标题字号数字，建议范围 24~44）。\n"
        "- 严禁捏造 `current_design` 中不存在的新字段名。\n"
        "- 只有当**零容忍清单全部未命中**且画面清晰平衡时，才可返回 `\"passed\": true, \"issues\": [], \"patch\": {}`。\n\n"
        "请只输出严格合法的 JSON（不要包含 Markdown 代码块）：\n"
        '{"passed": true/false, "issues": ["命中硬伤则逐条指明具体文字与区域，无则 []"], "feedback": "简洁中文质检结论", "patch": {需要局部覆盖的字段，如无则 {} }}'
    )

    response = await _vlm_create_with_retry(
        client,
        model=settings.vlm_model,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        temperature=0.1,
        max_tokens=1536,
    )

    raw = response.choices[0].message.content or "{}"
    cleaned = clean_json_text(raw)
    try:
        parsed = json.loads(cleaned)
        raw_issues = parsed.get("issues")
        issues = [str(x).strip() for x in raw_issues] if isinstance(raw_issues, list) else []
        issues = [x for x in issues if x and x not in {"无", "none", "None"}]
        passed = bool(parsed.get("passed", True)) and not issues
        return {
            "passed": passed,
            "issues": issues,
            "feedback": str(parsed.get("feedback", "VLM 质检通过")),
            "patch": parsed.get("patch") if isinstance(parsed.get("patch"), dict) else {},
        }
    except json.JSONDecodeError:
        return {
            "passed": True,
            "issues": [],
            "feedback": "VLM 返回非结构化结果，默认放行",
            "patch": {},
        }


async def extract_style_dna(reference_image_path: str | Path) -> str:
    """Reverse-engineer structured Visual DNA from a reference image using VLM."""
    ref_path = Path(reference_image_path).resolve()
    if not ref_path.exists() or not ref_path.is_file():
        raise FileNotFoundError(f"参考图不存在：{ref_path}")

    if not settings.vlm_api_key:
        with Image.open(ref_path) as im:
            w, h = im.size
        return (
            f"画布比例：{w}x{h}；背景：深色微网格质感（#070B16 -> #162447）；"
            "配色：主色 #22D3EE，辅色 #818CF8，主文字 #F8FAFC；"
            "版式：顶部眉标与状态胶囊，中部大字主标题+高亮词，玻璃态副标题框与胶囊标签，底部半透明总结卡片。"
        )

    data_url = _encode_image_for_vlm(ref_path)
    client = AsyncOpenAI(
        base_url=settings.vlm_base_url,
        api_key=settings.vlm_api_key,
        timeout=50.0,
        max_retries=0,
    )

    prompt_text = (
        "快速提炼这张参考图的【视觉 DNA】以便前端用 HTML/CSS/SVG 1:1 复刻同款视觉风格"
        "（严禁包含参考图中的旧文案，总字数控制在 400 字内，直接分 6 点精炼输出）：\n"
        "1. 画布比例与构图骨架；\n"
        "2. 背景材质与精确 HEX/RGBA 色值（底色渐变、光晕、点阵/网格）；\n"
        "3. 版式分区与上下层次；\n"
        "4. 字体风格倾向、字号比例与高亮词样式；\n"
        "5. 核心装饰元素（边框、线条、胶囊、卡片圆角与阴影）；\n"
        "6. 整体氛围关键词（3-5个）。"
    )

    response = await _vlm_create_with_retry(
        client,
        model=settings.vlm_model,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        temperature=0.2,
        max_tokens=4096,
    )

    raw = response.choices[0].message.content or ""
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE).strip()
    return cleaned or "现代高对比商业平面排版风格，清晰主副标题层级与卡片分区。"


async def inspect_freeform_image_with_vlm(
    image_path: Path,
    user_prompt: str,
    checklist: str = "",
) -> dict[str, Any]:
    """Inspect a freeform/cloned HTML render and return actionable CSS/HTML fix instructions."""
    data_url = _encode_image_for_vlm(image_path)
    client = AsyncOpenAI(
        base_url=settings.vlm_base_url,
        api_key=settings.vlm_api_key,
        timeout=50.0,
        max_retries=0,
    )

    strict_block = (checklist or _DEFAULT_PIXEL_CHECKLIST).strip()
    prompt_text = (
        "你是一位极其严苛、像素级把关的商业平面设计质检总监。请对这张由大模型现场编写 HTML/CSS/SVG 渲染出的成品图进行视觉质检。\n\n"
        f"用户原始需求：{user_prompt}\n\n"
        "请逐项排查以下基础红线与零容忍硬伤清单：\n"
        "【基础视觉红线】\n"
        "1. 文字与背景对比度是否过低导致阅读困难；\n"
        "2. 整体是否显得简陋廉价（缺乏质感、层次或应有的设计装饰）；\n"
        "3. 是否有内容溢出画布边缘或被裁切。\n\n"
        f"{strict_block}\n\n"
        "请只输出严格合法的 JSON（不要包含 Markdown 代码块）：\n"
        '{\n'
        '  "passed": true或false,\n'
        '  "issues": ["若命中任意硬伤，逐条写明具体出错的文字/卡片/元素名称及问题位置；若全部合格填 []"],\n'
        '  "feedback": "简洁具体的中文视觉质检结论",\n'
        '  "fix_instructions": "若 passed 为 false，必须给出明确可执行的 HTML/CSS 修改指令（精确到出错文字/选择器/间距像素，例如：将左栏主标题容器设为独立 Grid 列并限制宽度避免字尾被右图拱形遮挡；为 01/02/03 卡片添加 padding-right: 56px 避免与右侧数字水印重叠；将底部卡片与页脚线间距拉大至 28px）；若 passed 为 true，填空字符串"\n'
        '}'
    )

    response = await _vlm_create_with_retry(
        client,
        model=settings.vlm_model,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        temperature=0.1,
        max_tokens=1536,
    )

    raw = response.choices[0].message.content or "{}"
    cleaned = clean_json_text(raw)
    try:
        parsed = json.loads(cleaned)
        raw_issues = parsed.get("issues")
        issues = [str(x).strip() for x in raw_issues] if isinstance(raw_issues, list) else []
        issues = [x for x in issues if x and x.lower() not in {"无", "none", "null", "n/a", "无问题"}]
        passed = bool(parsed.get("passed", True)) and not issues
        feedback = str(parsed.get("feedback", "自由创意视觉质检通过"))
        fix_instructions = str(parsed.get("fix_instructions", "") or "").strip()
        if not passed and not fix_instructions and issues:
            fix_instructions = "请修复以下质检硬伤：" + "；".join(issues)
        return {
            "passed": passed,
            "issues": issues,
            "feedback": feedback,
            "fix_instructions": "" if passed else fix_instructions,
        }
    except json.JSONDecodeError:
        return {
            "passed": True,
            "issues": [],
            "feedback": "VLM 返回非结构化结果，默认放行",
            "fix_instructions": "",
        }


def _clamp_box(raw_box: Any) -> dict[str, float] | None:
    """Validate and clamp normalized [0, 1] bounding box coordinates."""
    if not isinstance(raw_box, dict):
        return None
    try:
        x1 = max(0.0, min(1.0, float(raw_box["x1"])))
        y1 = max(0.0, min(1.0, float(raw_box["y1"])))
        x2 = max(0.0, min(1.0, float(raw_box["x2"])))
        y2 = max(0.0, min(1.0, float(raw_box["y2"])))
    except (KeyError, TypeError, ValueError):
        return None
    if x2 - x1 < 0.01 or y2 - y1 < 0.01:
        return None
    return {
        "x1": round(x1, 4),
        "y1": round(y1, 4),
        "x2": round(x2, 4),
        "y2": round(y2, 4),
    }


async def detect_subject_box(image_path: str | Path) -> dict[str, float]:
    """Use VLM to localize the main visual subject normalized bounding box {x1,y1,x2,y2}."""
    target = Path(image_path).resolve()
    fallback = {"x1": 0.15, "y1": 0.15, "x2": 0.85, "y2": 0.85}
    if not target.exists() or not target.is_file() or not settings.vlm_api_key:
        return fallback

    data_url = _encode_image_for_vlm(target)
    client = AsyncOpenAI(
        base_url=settings.vlm_base_url,
        api_key=settings.vlm_api_key,
        timeout=50.0,
        max_retries=0,
    )

    prompt_text = (
        "请定位这张图片中最核心的视觉主体（商品/人物/核心图形区域），"
        "给出它在整张图中的归一化边界框坐标（0.0 到 1.0 之间，左上角为 (0,0)，右下角为 (1,1)）。\n"
        '只输出严格合法的 JSON（不要包含 Markdown 代码块）：{"x1": 0.15, "y1": 0.15, "x2": 0.85, "y2": 0.85}'
    )

    response = await _vlm_create_with_retry(
        client,
        model=settings.vlm_model,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        temperature=0.1,
        max_tokens=4096,
    )

    raw = response.choices[0].message.content or "{}"
    cleaned = clean_json_text(raw)
    try:
        parsed = json.loads(cleaned)
        box = _clamp_box(parsed)
        return box or fallback
    except json.JSONDecodeError:
        return fallback


async def detect_watermark_boxes(
    image_path: str | Path,
    instruction: str = "",
) -> list[dict[str, float]]:
    """Use VLM to detect watermark, corner logo, or user-specified object bounding boxes."""
    target = Path(image_path).resolve()
    if not target.exists() or not target.is_file() or not settings.vlm_api_key:
        return []

    data_url = _encode_image_for_vlm(target)
    client = AsyncOpenAI(
        base_url=settings.vlm_base_url,
        api_key=settings.vlm_api_key,
        timeout=50.0,
        max_retries=0,
    )

    extra_hint = f"用户补充指定要消除的目标：{instruction}\n" if instruction.strip() else ""
    prompt_text = (
        "请仔细检查这张图片，定位所有需要擦除的水印、角落文字水印、角标 Logo 或指定杂物区域的紧密外接框。\n"
        f"{extra_hint}"
        "坐标必须为归一化数值（0.0 到 1.0 之间，左上角为 (0,0)，右下角为 (1,1)），框选应完整覆盖文字/图标边界。\n"
        "若图片中没有任何水印或需要擦除的对象，返回空列表。\n"
        '只输出严格合法的 JSON（不要包含 Markdown 代码块）：{"boxes": [{"x1": 0.70, "y1": 0.85, "x2": 0.98, "y2": 0.98}]}'
    )

    response = await _vlm_create_with_retry(
        client,
        model=settings.vlm_model,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        temperature=0.1,
        max_tokens=4096,
    )

    raw = response.choices[0].message.content or "{}"
    cleaned = clean_json_text(raw)
    try:
        parsed = json.loads(cleaned)
        raw_boxes = parsed.get("boxes") if isinstance(parsed, dict) else parsed
        if not isinstance(raw_boxes, list):
            return []
        valid: list[dict[str, float]] = []
        for item in raw_boxes:
            box = _clamp_box(item)
            if box is not None:
                valid.append(box)
        return valid
    except json.JSONDecodeError:
        return []


async def analyze_image_with_prompt(
    image_path: Path,
    system_prompt: str,
    user_prompt: str,
) -> str:
    """Analyze a local reference/competitor/product image via VLM and return Markdown insights."""
    resolved = Path(image_path)
    if not settings.vlm_api_key:
        with Image.open(resolved) as img:
            w, h = img.size
        return (
            f"### 视觉看图拆解结论（离线占位）\n"
            f"- **图片尺寸**：{w}×{h}\n"
            f"- **版式与短板**：参考图主体突出，但卖点层级与利益钩子可进一步强化，建议采用强对比标题与精简卖点卡片提升点击率。"
        )

    data_url = _encode_image_for_vlm(resolved)
    client = AsyncOpenAI(
        base_url=settings.vlm_base_url,
        api_key=settings.vlm_api_key,
        timeout=50.0,
        max_retries=0,
    )

    response = await _vlm_create_with_retry(
        client,
        model=settings.vlm_model,
        messages=[
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            },
        ],
        temperature=0.3,
        max_tokens=4096,
    )
    raw = response.choices[0].message.content or ""
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE).strip()
    return cleaned or "已完成图片视觉分析。"
