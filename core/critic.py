"""VLM visual quality inspection loop with patch sanitization and local fallback."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image

from core.config import settings
from providers.vlm_provider import inspect_freeform_image_with_vlm, inspect_image_with_vlm


_OPTIONAL_TYPOGRAPHY_KEYS = {"title_size", "subtitle_size"}

PIXEL_ZERO_TOLERANCE_CHECKLIST = (
    "【像素级零容忍硬伤清单（必须逐项放大核查）】\n"
    "1. 文字压图边缘：主标题、副标题、标签或正文是否被旁边/下方的图片容器边缘截断、压线或半遮挡"
    "（故意做在深色渐变蒙层 scrimmed overlay 内的图文叠加除外）；\n"
    "2. 文字互撞与水印冲突：正文、卡片标题/描述是否与大号数字水印（如 01/02/03）、印章或侧边竖排装饰字发生交叉、贴边或重叠；\n"
    "3. 线条穿字与表格裁切：SVG 装饰线、趋势折线或水平分割线是否从任何文字中部横穿；表格首列编号（如 01~04）或文字是否被左侧彩色竖条/容器边缘裁切半个字；\n"
    "4. 图表数值叠字：ECharts 柱状+折线双轴组合图中，柱顶数值与折线数据点数值是否发生重叠；\n"
    "5. 边缘窒息：内容卡片底边是否紧贴页脚分割线或页脚文字（缺少 24px 以上呼吸留白），或任意文字/图形贴死画布边缘；\n"
    "6. 9:16 竖屏失衡：若为竖屏长幅（如 9:16 抖音封面），是否出现上下大片空洞、主标题字号过小或价格锚点偏弱导致缺乏视觉冲击力。"
)

CRITIC_IRON_RULE = (
    "【质检铁律】只要命中上述「像素级零容忍硬伤清单」中的任意 1 条，严禁判为通过（必须返回 `\"passed\": false`），"
    "且必须在 `issues` 数组中逐条指明具体出错的文字/元素及位置，并在 `fix_instructions`（或 `patch`）中给出可执行的精确修正方案，强制触发自愈重试。"
)


def _normalize_issues(raw_issues: Any) -> list[str]:
    """Normalize VLM issues into a clean non-empty string list."""
    if isinstance(raw_issues, str):
        candidates = [line.strip(" -•\t") for line in raw_issues.splitlines()]
    elif isinstance(raw_issues, list):
        candidates = [str(item).strip() for item in raw_issues]
    else:
        return []
    ignore = {"", "无", "none", "null", "n/a", "无问题", "暂无", "未发现"}
    return [c for c in candidates if c and c.lower() not in ignore]


def _enforce_zero_tolerance(
    result: dict[str, Any],
    *,
    is_freeform: bool,
) -> dict[str, Any]:
    """Enforce zero-tolerance iron rule: any reported issue forces passed=False."""
    issues = _normalize_issues(result.get("issues"))
    passed = bool(result.get("passed", True))
    feedback = str(result.get("feedback") or "").strip()

    if issues:
        passed = False
        if not feedback or "通过" in feedback:
            feedback = f"命中视觉硬伤（{len(issues)}项）：" + "；".join(issues[:3])

    out: dict[str, Any] = {
        "passed": passed,
        "feedback": feedback or ("视觉质检通过" if passed else "未通过视觉质检，存在排版或遮挡问题"),
        "issues": issues,
    }

    if is_freeform:
        fix = str(result.get("fix_instructions") or "").strip()
        if not passed and not fix:
            fix = (
                "请严格修复以下像素级硬伤："
                + ("；".join(issues) if issues else out["feedback"])
                + "（调整 CSS Grid/Flex 分栏边界、增加 padding-right 与页脚留白，禁止文字被图片或水印遮挡）。"
            )
        out["fix_instructions"] = "" if passed else fix
    else:
        patch = result.get("patch") if isinstance(result.get("patch"), dict) else {}
        out["patch"] = patch if not passed else {}
    return out


def _sanitize_patch(patch: Any, current_design: dict[str, Any]) -> dict[str, Any]:
    """Filter VLM patch to existing keys plus optional title_size / subtitle_size."""
    if not isinstance(patch, dict):
        return {}
    allowed_keys = set(current_design.keys()) | _OPTIONAL_TYPOGRAPHY_KEYS
    sanitized: dict[str, Any] = {}
    for key, value in patch.items():
        if key not in allowed_keys:
            continue
        if key == "title_size":
            try:
                num = int(round(float(value)))
                sanitized[key] = max(40, min(140, num))
            except (TypeError, ValueError):
                continue
        elif key == "subtitle_size":
            try:
                num = int(round(float(value)))
                sanitized[key] = max(18, min(64, num))
            except (TypeError, ValueError):
                continue
        elif isinstance(value, dict) and isinstance(current_design.get(key), dict):
            nested = {
                nk: nv
                for nk, nv in value.items()
                if nk in current_design[key] or nk in _OPTIONAL_TYPOGRAPHY_KEYS
            }
            if nested:
                sanitized[key] = nested
        else:
            sanitized[key] = value
    return sanitized


async def inspect_design(
    image_path: str | Path,
    current_design_json: dict[str, Any],
) -> dict[str, Any]:
    """Inspect a rendered PNG for overflow, contrast, and crowding.

    Returns:
        {"passed": bool, "feedback": str, "issues": list[str], "patch": dict}
    """
    target = Path(image_path).resolve()
    if not target.exists() or not target.is_file():
        return {
            "passed": False,
            "feedback": f"渲染文件不存在：{target}",
            "issues": [f"渲染文件不存在：{target.name}"],
            "patch": {},
        }

    try:
        with Image.open(target) as img:
            width, height = img.size
            file_kb = target.stat().st_size / 1024.0
    except Exception as exc:
        return {
            "passed": False,
            "feedback": f"PNG 图片校验失败：{exc}",
            "issues": [f"PNG 图片校验失败：{exc}"],
            "patch": {},
        }

    if not settings.vlm_api_key:
        return {
            "passed": True,
            "feedback": (
                f"本地渲染校验通过（{width}x{height}px, {file_kb:.1f}KB）。"
                "未配置 VLM_API_KEY，已自动降级放行。"
            ),
            "issues": [],
            "patch": {},
        }

    result = await inspect_image_with_vlm(
        target,
        current_design_json,
        checklist=f"{PIXEL_ZERO_TOLERANCE_CHECKLIST}\n{CRITIC_IRON_RULE}",
    )
    result["patch"] = _sanitize_patch(result.get("patch"), current_design_json or {})
    return _enforce_zero_tolerance(result, is_freeform=False)


async def inspect_freeform_design(
    image_path: str | Path,
    user_prompt: str,
) -> dict[str, Any]:
    """Inspect a freeform or style-cloned PNG via VLM and return fix_instructions.

    Returns:
        {"passed": bool, "feedback": str, "issues": list[str], "fix_instructions": str}
    """
    target = Path(image_path).resolve()
    if not target.exists() or not target.is_file():
        return {
            "passed": False,
            "feedback": f"渲染文件不存在：{target}",
            "issues": ["渲染 PNG 文件缺失"],
            "fix_instructions": "请重新渲染生成有效的 HTML PNG 成品。",
        }

    try:
        with Image.open(target) as img:
            width, height = img.size
            file_kb = target.stat().st_size / 1024.0
    except Exception as exc:
        return {
            "passed": False,
            "feedback": f"PNG 图片校验失败：{exc}",
            "issues": [f"PNG 文件损坏或不可读：{exc}"],
            "fix_instructions": "请确保输出完整合法的 HTML 文档。",
        }

    if not settings.vlm_api_key:
        return {
            "passed": True,
            "feedback": (
                f"本地自由渲染校验通过（{width}x{height}px, {file_kb:.1f}KB）。"
                "未配置 VLM_API_KEY，已自动降级放行。"
            ),
            "issues": [],
            "fix_instructions": "",
        }

    result = await inspect_freeform_image_with_vlm(
        target,
        user_prompt,
        checklist=f"{PIXEL_ZERO_TOLERANCE_CHECKLIST}\n{CRITIC_IRON_RULE}",
    )
    return _enforce_zero_tolerance(result, is_freeform=True)
