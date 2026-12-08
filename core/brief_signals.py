"""Lightweight brief-signal detection for the ``POST /tasks`` soft gate.

The design consultant (``POST /consult``) is the intended path for vague
requests, but an agent may legitimately call ``create_design_task`` directly.
Rather than blocking that call, the engine performs a cheap, deterministic
scan of the incoming prompt and returns a *warning* when two key signals are
missing at the same time:

* **style / palette signal** — a brand kit, attached reference material, or
  explicit style / palette / colour wording;
* **core copy signal** — an explicit headline, sub-headline, selling point,
  bullet list or other structured brief content.

The gate never rejects a request; it only attaches an advisory string so the
caller can decide whether to refine the brief first.
"""

from __future__ import annotations

import re
from typing import Any

# --- style / palette signals -------------------------------------------------
_STYLE_PATTERNS: tuple[str, ...] = (
    r"风格",
    r"配色",
    r"色板",
    r"色卡",
    r"调性",
    r"主色",
    r"辅色",
    r"强调色",
    r"背景色",
    r"底色",
    r"色值",
    r"HEX",
    r"#[0-9a-fA-F]{6}",
    r"质感",
    r"高级感",
    r"高级感",
    r"极简",
    r"杂志",
    r"复古",
    r"国风",
    r"赛博",
    r"暗黑",
    r"莫兰迪",
    r"撞色",
    r"渐变",
    r"字体",
    r"视觉",
    r"调色",
    r"palette",
    r"colour",
    r"color",
    r"style",
    r"brand",
)

# --- core copy signals -------------------------------------------------------
_COPY_PATTERNS: tuple[str, ...] = (
    r"主标题",
    r"副标题",
    r"小标题",
    r"标题",
    r"文案",
    r"卖点",
    r"要点",
    r"核心信息",
    r"核心文案",
    r"必含",
    r"正文",
    r"口号",
    r"slogan",
    r"栏目",
    r"结构化\s*Brief",
    r"eyebrow",
    r"subtitle",
    r"title",
    r"headline",
    r"copy",
)

# Quoted copy in any of the common Chinese / Latin quote pairs also counts.
_QUOTED_COPY_RE = re.compile(r"[「『“\"][^」』”\"]{2,}[」』”\"]")

_STYLE_RE = re.compile("|".join(_STYLE_PATTERNS), re.IGNORECASE)
_COPY_RE = re.compile("|".join(_COPY_PATTERNS), re.IGNORECASE)

STYLE_SIGNAL = "style_or_palette"
COPY_SIGNAL = "core_copy"

WARNING_TEMPLATE = (
    "检测到 prompt 缺少{缺项}信号，建议先调用 `consult_design_brief` 细化需求以提升成图精准度。"
)


def _has_files(files: list[str] | None) -> bool:
    return any(str(f).strip() for f in (files or []))


def detect_brief_signals(
    prompt: str,
    brand_kit_id: str = "",
    files: list[str] | None = None,
) -> dict[str, bool]:
    """Return which brief signals are present in the incoming request.

    ``brand_kit_id`` satisfies the style signal on its own; attached files
    (reference photography /底图) also satisfy it, because the visual
    direction is then carried by the material rather than by wording.
    """
    text = (prompt or "").strip()

    style_ok = bool(
        (brand_kit_id or "").strip()
        or _has_files(files)
        or _STYLE_RE.search(text)
    )
    copy_ok = bool(_COPY_RE.search(text) or _QUOTED_COPY_RE.search(text))

    return {STYLE_SIGNAL: style_ok, COPY_SIGNAL: copy_ok}


def build_task_warning(
    prompt: str,
    brand_kit_id: str = "",
    files: list[str] | None = None,
) -> str:
    """Return the advisory warning string, or an empty string when not needed."""
    signals = detect_brief_signals(prompt, brand_kit_id=brand_kit_id, files=files)
    missing = [name for name, present in signals.items() if not present]
    if len(missing) < 2:
        return ""
    labels = {
        STYLE_SIGNAL: "风格/配色/品牌",
        COPY_SIGNAL: "主标题/核心文案",
    }
    joined = "、".join(labels[name] for name in missing)
    return WARNING_TEMPLATE.format(缺项=joined)


def annotate_task_response(
    payload: dict[str, Any],
    prompt: str,
    brand_kit_id: str = "",
    files: list[str] | None = None,
) -> dict[str, Any]:
    """Attach a ``warning`` key to a task-creation response when appropriate."""
    warning = build_task_warning(prompt, brand_kit_id=brand_kit_id, files=files)
    if warning:
        payload["warning"] = warning
    return payload


__all__ = [
    "COPY_SIGNAL",
    "STYLE_SIGNAL",
    "annotate_task_response",
    "build_task_warning",
    "detect_brief_signals",
]
