"""Brand Kit asset library: list/read/save client brand specifications.

A brand kit is a YAML file under ``brand_kits/`` describing palette, typography,
logo, tone of voice and footer signature. The kit can be injected into any
freeform or multi-page series prompt so repeated work for the same client keeps
a locked visual identity.
"""

from __future__ import annotations

import base64
import mimetypes
import re
from pathlib import Path
from typing import Any

import yaml

from core.config import settings

BRAND_KITS_DIR: Path = (settings.base_dir / "brand_kits").resolve()
BRAND_KIT_ASSETS_DIR: Path = BRAND_KITS_DIR / "assets"

_REQUIRED_COLOR_KEYS = ("primary", "secondary", "background", "text", "accent")
_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _ensure_dirs() -> None:
    """Ensure brand kit and asset directories exist."""
    BRAND_KITS_DIR.mkdir(parents=True, exist_ok=True)
    BRAND_KIT_ASSETS_DIR.mkdir(parents=True, exist_ok=True)


def _kit_file(kit_id: str) -> Path:
    return BRAND_KITS_DIR / f"{kit_id}.yaml"


def _clean_hex(value: Any, fallback: str = "#000000") -> str:
    """Normalize and validate a HEX color, returning fallback when invalid."""
    text = str(value or "").strip()
    if _HEX_RE.match(text):
        return text.upper() if text.startswith("#") else text
    return fallback


def _normalize_kit(data: dict[str, Any], fallback_id: str = "") -> dict[str, Any]:
    """Validate and normalize a raw brand kit mapping."""
    kit = dict(data or {})
    kit_id = str(kit.get("id") or fallback_id).strip()
    if not _ID_RE.match(kit_id):
        raise ValueError(f"品牌 ID 不合法：{kit_id!r}（仅允许字母、数字、下划线与短横线）")

    colors_raw = kit.get("colors") if isinstance(kit.get("colors"), dict) else {}
    colors: dict[str, str] = {}
    defaults = {
        "primary": "#2563EB",
        "secondary": "#E2E8F0",
        "background": "#FFFFFF",
        "text": "#0F172A",
        "accent": "#F59E0B",
    }
    for key in _REQUIRED_COLOR_KEYS:
        colors[key] = _clean_hex(colors_raw.get(key), defaults[key])
    for key, value in colors_raw.items():
        if key not in colors and _HEX_RE.match(str(value or "").strip()):
            colors[str(key)] = str(value).strip()

    fonts_raw = kit.get("fonts") if isinstance(kit.get("fonts"), dict) else {}
    fonts = {
        "heading": str(fonts_raw.get("heading") or "SourceHanSansSC").strip(),
        "body": str(fonts_raw.get("body") or "SourceHanSansSC").strip(),
    }

    tone_raw = kit.get("tone_of_voice")
    if isinstance(tone_raw, dict):
        tone = {
            "style": str(tone_raw.get("style") or tone_raw.get("description") or "").strip(),
            "banned_words": [
                str(w).strip() for w in (tone_raw.get("banned_words") or []) if str(w).strip()
            ],
        }
    else:
        tone = {"style": str(tone_raw or "").strip(), "banned_words": []}

    normalized = {
        "id": kit_id,
        "name": str(kit.get("name") or kit_id).strip(),
        "industry": str(kit.get("industry") or "").strip(),
        "colors": colors,
        "fonts": fonts,
        "logo_path": str(kit.get("logo_path") or "").strip(),
        "tone_of_voice": tone,
        "footer_signature": str(kit.get("footer_signature") or "").strip(),
    }
    # Preserve any extra user-defined metadata (e.g. website, contact).
    for key, value in kit.items():
        if key not in normalized:
            normalized[key] = value
    return normalized


def list_brand_kits() -> list[dict[str, Any]]:
    """List all saved brand kits with metadata and logo availability."""
    _ensure_dirs()
    kits: list[dict[str, Any]] = []
    for yaml_file in sorted(BRAND_KITS_DIR.glob("*.yaml")):
        try:
            raw = yaml.safe_load(yaml_file.read_text(encoding="utf-8")) or {}
            if not isinstance(raw, dict):
                continue
            kit = _normalize_kit(raw, fallback_id=yaml_file.stem)
        except (yaml.YAMLError, ValueError, OSError):
            continue
        logo = _resolve_logo_path(kit)
        kits.append(
            {
                "id": kit["id"],
                "name": kit["name"],
                "industry": kit["industry"],
                "colors": kit["colors"],
                "fonts": kit["fonts"],
                "footer_signature": kit["footer_signature"],
                "logo_path": kit["logo_path"],
                "has_logo": bool(logo and logo.exists()),
            }
        )
    return kits


def get_brand_kit(kit_id: str) -> dict[str, Any] | None:
    """Load one brand kit by ID, returning None when absent or invalid."""
    target_id = str(kit_id or "").strip()
    if not target_id or not _ID_RE.match(target_id):
        return None
    _ensure_dirs()
    path = _kit_file(target_id)
    if not path.exists():
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            return None
        return _normalize_kit(raw, fallback_id=target_id)
    except (yaml.YAMLError, ValueError, OSError):
        return None


def save_brand_kit(kit_data: dict[str, Any]) -> dict[str, Any]:
    """Validate and persist a brand kit YAML. Returns the normalized kit."""
    if not isinstance(kit_data, dict):
        raise ValueError("品牌配置必须是 JSON/YAML 对象")
    _ensure_dirs()
    kit = _normalize_kit(kit_data)
    path = _kit_file(kit["id"])
    path.write_text(
        yaml.safe_dump(kit, allow_unicode=True, sort_keys=False, default_flow_style=False),
        encoding="utf-8",
    )
    return kit


def _resolve_logo_path(kit: dict[str, Any]) -> Path | None:
    """Resolve logo_path relative to brand_kits/ (or project root for absolute-relative paths)."""
    raw = str(kit.get("logo_path") or "").strip()
    if not raw:
        return None
    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate if candidate.exists() else None
    for base in (BRAND_KITS_DIR, settings.base_dir):
        resolved = (base / candidate).resolve()
        if resolved.exists() and resolved.is_file():
            return resolved
    return None


def _logo_data_uri(kit: dict[str, Any]) -> str | None:
    """Read the kit logo and return a base64 data URI suitable for <img src>."""
    logo = _resolve_logo_path(kit)
    if logo is None:
        return None
    mime, _ = mimetypes.guess_type(str(logo))
    if not mime:
        mime = "image/svg+xml" if logo.suffix.lower() == ".svg" else "image/png"
    try:
        encoded = base64.b64encode(logo.read_bytes()).decode("ascii")
    except OSError:
        return None
    return f"data:{mime};base64,{encoded}"


def format_brand_kit_prompt(kit_id: str) -> tuple[str, str | None]:
    """Return (hard brand-spec prompt, logo base64 data URI or None).

    The prompt is intended to be appended to any freeform HTML / series-plan
    system prompt. It locks palette, typography, signature and logo usage.
    """
    kit = get_brand_kit(kit_id)
    if kit is None:
        return "", None

    colors = kit["colors"]
    fonts = kit["fonts"]
    tone = kit.get("tone_of_voice") or {}
    banned = "、".join(tone.get("banned_words") or [])
    signature = kit.get("footer_signature") or ""
    logo_uri = _logo_data_uri(kit)

    lines = [
        "【品牌资产规范 BRAND KIT（最高优先级硬性锁定，任何情况下不得偏离）】",
        f"品牌名称：{kit['name']}" + (f"｜行业：{kit['industry']}" if kit.get("industry") else ""),
        "1. 色板必须 100% 使用以下精确 HEX，不得替换或新增品牌主色：",
        f"   - primary 主色：{colors['primary']}",
        f"   - secondary 辅助色：{colors['secondary']}",
        f"   - background 背景色：{colors['background']}",
        f"   - text 正文色：{colors['text']}",
        f"   - accent 强调色：{colors['accent']}",
        f"2. 字体：标题必须使用 `{fonts['heading']}`，正文必须使用 `{fonts['body']}`；"
        "两者均已本地离线注入，末尾仍需保留 `\"PingFang SC\", \"Microsoft YaHei\", \"Noto Sans SC\", sans-serif` 兜底。",
    ]
    if logo_uri:
        lines.append(
            "3. 品牌 Logo：必须通过 `<img src=\"{{BRAND_LOGO}}\" alt=\"品牌 Logo\" "
            "class=\"brand-logo\" style=\"height:56px;width:auto;\" />` 引用，"
            "渲染器会自动替换为官方 Logo 的 base64；严禁自行绘制替代 Logo 或使用外部图片链接。"
        )
    else:
        lines.append("3. 品牌 Logo：本品牌未配置 Logo，请勿虚构品牌标识。")
    if signature:
        lines.append(
            f"4. 页脚署名：画面底部必须原样出现署名文字「{signature}」"
            "（建议置于 1px 细线之上，与页眉形成品牌秩序）。"
        )
    else:
        lines.append("4. 页脚署名：本品牌未配置，请保持简洁页脚。")
    tone_style = str(tone.get("style") or "").strip()
    if tone_style or banned:
        lines.append("5. 文案口吻：" + (tone_style or "保持品牌一贯专业调性"))
        if banned:
            lines.append(f"   禁用词（严禁出现）：{banned}")
    lines.append("以上品牌规范优先于用户临时偏好；若与用户要求冲突，保留品牌规范并向用户说明。")
    return "\n".join(lines), logo_uri


def apply_brand_to_series_dna(series_dna: dict[str, Any], kit: dict[str, Any]) -> dict[str, Any]:
    """Deterministically lock a series_dna palette/typography to the brand kit."""
    dna = dict(series_dna or {})
    colors = kit.get("colors") or {}
    palette = dict(dna.get("palette") or {})
    palette.update(
        {
            "background_hex": colors.get("background", palette.get("background_hex", "#FFFFFF")),
            "surface_hex": colors.get("secondary", palette.get("surface_hex", "#F1F5F9")),
            "ink_primary_hex": colors.get("text", palette.get("ink_primary_hex", "#0F172A")),
            "ink_secondary_hex": colors.get("text", palette.get("ink_secondary_hex", "#475569")),
            "accent_hex": colors.get("accent", palette.get("accent_hex", "#2563EB")),
            "line_hex": colors.get("secondary", palette.get("line_hex", "#CBD5E1")),
        }
    )
    fonts = kit.get("fonts") or {}
    dna["palette"] = palette
    dna["style_name"] = f"{kit.get('name', '')} 品牌视觉体系".strip()
    dna["typography"] = (
        f"标题使用品牌指定字体 {fonts.get('heading', '')}，正文使用 {fonts.get('body', '')}；"
        "保持统一的字距与层级节奏。"
    )
    signature = kit.get("footer_signature") or ""
    if signature:
        dna["footer_spec"] = f"页脚必须原样显示品牌署名「{signature}」，并保持全套位置一致。"
    dna["brand_kit_id"] = kit.get("id", "")
    dna["brand_colors"] = dict(colors)
    return dna


__all__ = [
    "BRAND_KITS_DIR",
    "BRAND_KIT_ASSETS_DIR",
    "apply_brand_to_series_dna",
    "format_brand_kit_prompt",
    "get_brand_kit",
    "list_brand_kits",
    "save_brand_kit",
]