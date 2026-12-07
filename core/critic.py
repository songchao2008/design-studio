"""VLM visual quality inspection loop with patch sanitization and local fallback."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image

from core.config import settings
from providers.vlm_provider import inspect_freeform_image_with_vlm, inspect_image_with_vlm


_OPTIONAL_TYPOGRAPHY_KEYS = {"title_size", "subtitle_size"}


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
        {"passed": bool, "feedback": str, "patch": dict}
    """
    target = Path(image_path).resolve()
    if not target.exists() or not target.is_file():
        return {
            "passed": False,
            "feedback": f"渲染文件不存在：{target}",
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
            "patch": {},
        }

    if not settings.vlm_api_key:
        return {
            "passed": True,
            "feedback": (
                f"本地渲染校验通过（{width}x{height}px, {file_kb:.1f}KB）。"
                "未配置 VLM_API_KEY，已自动降级放行。"
            ),
            "patch": {},
        }

    result = await inspect_image_with_vlm(target, current_design_json)
    result["patch"] = _sanitize_patch(result.get("patch"), current_design_json or {})
    return result


async def inspect_freeform_design(
    image_path: str | Path,
    user_prompt: str,
) -> dict[str, Any]:
    """Inspect a freeform or style-cloned PNG via VLM and return fix_instructions.

    Returns:
        {"passed": bool, "feedback": str, "fix_instructions": str}
    """
    target = Path(image_path).resolve()
    if not target.exists() or not target.is_file():
        return {
            "passed": False,
            "feedback": f"渲染文件不存在：{target}",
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
            "fix_instructions": "请确保输出完整合法的 HTML 文档。",
        }

    if not settings.vlm_api_key:
        return {
            "passed": True,
            "feedback": (
                f"本地自由渲染校验通过（{width}x{height}px, {file_kb:.1f}KB）。"
                "未配置 VLM_API_KEY，已自动降级放行。"
            ),
            "fix_instructions": "",
        }

    return await inspect_freeform_image_with_vlm(target, user_prompt)
