"""Shared media, Brand Kit, canvas, and VLM inspection helpers for orchestrator tracks."""

from __future__ import annotations

import re
import sys
from html import escape as html_escape
from pathlib import Path
from typing import Any

from PIL import Image

from core.brand_kit import apply_brand_to_series_dna, format_brand_kit_prompt, get_brand_kit
from core.config import settings
from core.critic import inspect_design, inspect_freeform_design
from providers.image_provider import cutout_and_whitebg, generate_background_image
from providers.vlm_provider import extract_style_dna
from renderers.html_renderer import resolve_media_assets_in_html

_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def collect_latest_files(task: dict[str, Any], explicit_files: list[str] | None) -> list[str]:
    """Use explicit files if provided; otherwise recover latest files from task history."""
    if explicit_files:
        return [f for f in explicit_files if f]
    history = task.get("history") or []
    for entry in reversed(history):
        entry_files = entry.get("files") or []
        if entry_files:
            return [str(f) for f in entry_files if f]
    return []


def resolve_local_file(raw_path: str | None) -> Path | None:
    """Resolve a local file path relative to base_dir if needed and verify existence."""
    if not raw_path:
        return None
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = (settings.base_dir / candidate).resolve()
    if candidate.exists() and candidate.is_file():
        return candidate
    return None


def resolve_brand_kit_id(
    explicit_id: str,
    task: dict[str, Any],
    current_design: dict[str, Any] | None,
) -> str:
    """Resolve the active brand kit from the request, saved design, or task history."""
    if (explicit_id or "").strip():
        return explicit_id.strip()
    if isinstance(current_design, dict) and str(current_design.get("brand_kit_id") or "").strip():
        return str(current_design.get("brand_kit_id")).strip()
    for entry in task.get("history") or []:
        stored = str(entry.get("brand_kit_id") or "").strip()
        if stored:
            return stored
    return ""


def enforce_brand_html(html_code: str, kit: dict[str, Any] | None, logo_uri: str | None) -> str:
    """Deterministically lock brand palette, typography, logo and footer into generated HTML."""
    if not html_code or not kit:
        return html_code
    html = html_code

    if logo_uri:
        html = re.sub(r"\{\{\s*BRAND_LOGO\s*\}\}", lambda _: logo_uri, html)
    else:
        html = re.sub(r"\{\{\s*BRAND_LOGO\s*\}\}", "", html)

    colors = kit.get("colors") or {}
    fonts = kit.get("fonts") or {}
    heading = str(fonts.get("heading") or "").replace('"', "")
    body_font = str(fonts.get("body") or "").replace('"', "")
    signature = str(kit.get("footer_signature") or "")

    if 'id="brand-kit-lock"' not in html:
        style = (
            '<style id="brand-kit-lock">\n'
            ":root {\n"
            f'  --brand-primary: {colors.get("primary", "")};\n'
            f'  --brand-secondary: {colors.get("secondary", "")};\n'
            f'  --brand-background: {colors.get("background", "")};\n'
            f'  --brand-text: {colors.get("text", "")};\n'
            f'  --brand-accent: {colors.get("accent", "")};\n'
            "}\n"
            f'body {{ color: {colors.get("text", "")}; font-family: "{body_font}", "PingFang SC", "Microsoft YaHei", "Noto Sans SC", sans-serif; }}\n'
            f'h1, h2, h3, h4, .brand-heading {{ font-family: "{heading}", "Songti SC", "PingFang SC", "Microsoft YaHei", sans-serif; }}\n'
            ".brand-kit-footer { display: flex; align-items: center; gap: 14px; font-size: 22px; letter-spacing: 0.06em; }\n"
            ".brand-kit-footer img { height: 42px; width: auto; display: block; }\n"
            "</style>"
        )
        lower = html.lower()
        head_close = lower.rfind("</head>")
        if head_close != -1:
            html = html[:head_close] + style + "\n" + html[head_close:]
        else:
            html = style + "\n" + html

    brand_name = str(kit.get("name") or "").strip()
    has_native_footer = bool(re.search(r"<footer[\s>]", html, re.I)) or 'class="footer"' in html
    # 页面已自带中文品牌页脚时，不再追加上带英文的绝对定位页脚，避免重复与叠字
    if brand_name and brand_name in html and has_native_footer:
        signature = ""
        # 清除模型从上版复制过来的冗余页脚块（仅剩 Logo，会与原页脚文字重叠）
        html = re.sub(
            r'<div[^>]*id="brand-kit-footer"[^>]*>[\s\S]*?</div>\s*',
            "",
            html,
            count=1,
            flags=re.I,
        )

    if signature and signature not in html:
        logo_img = f'<img src="{logo_uri}" alt="品牌 Logo" class="brand-logo" />' if logo_uri else ""
        footer = (
            f'<div id="brand-kit-footer" class="brand-kit-footer" style="position:absolute;font-size:22px;'
            f'left:48px;right:48px;bottom:32px;padding-top:12px;border-top:1px solid {colors.get("secondary", "#CBD5E1")};'
            f'color:{colors.get("text", "#0F172A")};z-index:60;">'
            f"{logo_img}<span>{html_escape(signature)}</span></div>"
        )
        lower = html.lower()
        body_close = lower.rfind("</body>")
        if body_close != -1:
            html = html[:body_close] + footer + "\n" + html[body_close:]
        else:
            html = html + footer
    return html


def slot_dimensions(aspect_ratio: str, canvas: dict[str, Any]) -> tuple[int, int]:
    """Map an image slot aspect_ratio to clean pixel generation dimensions."""
    ratio = (aspect_ratio or "").strip().replace("：", ":")
    mapping = {
        "1:1": (1024, 1024),
        "3:4": (900, 1200),
        "4:3": (1200, 900),
        "16:9": (1280, 720),
        "9:16": (720, 1280),
    }
    if ratio in mapping:
        return mapping[ratio]
    cw = int(canvas.get("width", 900))
    ch = int(canvas.get("height", 1200))
    if cw > ch * 1.2:
        return (1280, 720)
    if abs(cw - ch) < 120:
        return (1024, 1024)
    return (900, 1200)


def extract_image_attachments(raw_files: list[str]) -> list[str]:
    """Return existing local image paths from raw_files."""
    images: list[str] = []
    for raw in raw_files or []:
        candidate = resolve_local_file(raw)
        if candidate is not None and candidate.suffix.lower() in _IMAGE_EXTENSIONS:
            images.append(str(candidate))
    return images


def filter_existing_media_assets(raw_map: Any) -> dict[str, str]:
    """Keep valid file:/// or data: media entries across task revisions."""
    if not isinstance(raw_map, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw_map.items():
        if isinstance(k, str) and isinstance(v, str) and v.strip():
            val = v.strip()
            if val.startswith(("data:", "file://")):
                out[k] = val
            else:
                local = resolve_local_file(val)
                if local is not None:
                    out[k] = local.as_uri()
    return out


def has_all_media_in_html(html_code: str, media_assets: dict[str, str] | None) -> bool:
    """Return True if media_assets is empty or at least one asset URI is present in HTML."""
    if not media_assets:
        return True
    lower = (html_code or "").lower()
    if "<img" not in lower:
        return False
    return any(uri in (html_code or "") for uri in media_assets.values() if uri)


def fallback_embed_media_html(html_code: str, media_assets: dict[str, str] | None) -> str:
    """Inject a balanced framed image block only if LLM omitted provided media_assets."""
    if not media_assets or has_all_media_in_html(html_code, media_assets):
        return html_code
    first_uri = next(iter(media_assets.values()))
    block = (
        '<div class="p6-media-fallback" style="position:relative;margin:20px auto;width:82%;height:340px;'
        'border-radius:14px;overflow:hidden;border:1px solid rgba(0,0,0,0.12);z-index:5;">'
        f'<img src="{html_escape(first_uri, quote=True)}" alt="摄影配图" '
        'style="width:100%;height:100%;object-fit:cover;display:block;" /></div>'
    )
    lower = html_code.lower()
    body_close = lower.rfind("</body>")
    if body_close != -1:
        return html_code[:body_close] + block + "\n" + html_code[body_close:]
    return html_code + block


async def prepare_media_assets(
    task_id: str,
    version: int,
    slots: list[dict[str, Any]] | None,
    user_image_files: list[str],
    canvas: dict[str, Any],
    instruction: str,
    suffix: str = "",
) -> dict[str, str]:
    """Materialize user_file (with optional rembg cutout) and ai_generate slots into outputs/assets/."""
    assets_dir = (settings.outputs_dir / "assets").resolve()
    assets_dir.mkdir(parents=True, exist_ok=True)
    resolved: dict[str, str] = {}
    wants_cutout_global = any(k in (instruction or "") for k in ("抠图", "去背景", "透明底", "主体抠图"))
    used_user_indices: set[int] = set()

    for idx, raw_slot in enumerate((slots or [])[:2]):
        if not isinstance(raw_slot, dict):
            continue
        raw_id = str(raw_slot.get("slot_id") or f"photo_{idx}")
        slot_id = re.sub(r"[^a-zA-Z0-9_-]", "_", raw_id).strip("_") or f"photo_{idx}"
        source = str(raw_slot.get("source") or "ai_generate").strip().lower()

        if source == "user_file" and user_image_files:
            try:
                file_index = int(raw_slot.get("file_index") or 0)
            except (TypeError, ValueError):
                file_index = 0
            file_index = max(0, min(len(user_image_files) - 1, file_index))
            used_user_indices.add(file_index)
            src_path = Path(user_image_files[file_index]).resolve()
            want_cutout = bool(raw_slot.get("cutout")) or wants_cutout_global
            if want_cutout:
                cut_dir = assets_dir / f"{task_id}_v{version}{suffix}_{slot_id}_cutout"
                cut_res = cutout_and_whitebg(src_path, cut_dir, white_bg=False)
                out_file = assets_dir / f"{task_id}_v{version}{suffix}_{slot_id}.png"
                out_file.write_bytes(Path(cut_res["cutout_path"]).read_bytes())
                resolved[slot_id] = out_file.resolve().as_uri()
            else:
                resolved[slot_id] = src_path.as_uri()
        else:
            slot_prompt = str(raw_slot.get("prompt") or instruction).strip()
            aspect_ratio = str(raw_slot.get("aspect_ratio") or "").strip()
            w, h = slot_dimensions(aspect_ratio, canvas)
            target_file = (assets_dir / f"{task_id}_v{version}{suffix}_{slot_id}.png").resolve()
            saved = await generate_background_image(
                prompt=slot_prompt,
                width=w,
                height=h,
                output_path=target_file,
            )
            resolved[slot_id] = Path(saved).resolve().as_uri()

    if not suffix:
        for idx, img_path_str in enumerate(user_image_files[:2]):
            if idx in used_user_indices:
                continue
            slot_id = "user_photo" if idx == 0 else f"user_photo_{idx}"
            if slot_id in resolved:
                continue
            src_path = Path(img_path_str).resolve()
            if wants_cutout_global:
                cut_dir = assets_dir / f"{task_id}_v{version}_{slot_id}_cutout"
                cut_res = cutout_and_whitebg(src_path, cut_dir, white_bg=False)
                out_file = assets_dir / f"{task_id}_v{version}_{slot_id}.png"
                out_file.write_bytes(Path(cut_res["cutout_path"]).read_bytes())
                resolved[slot_id] = out_file.resolve().as_uri()
            else:
                resolved[slot_id] = src_path.as_uri()

    return resolved


def detect_target_page_indices(instruction: str, total_pages: int) -> list[int]:
    """Identify specific 0-based page indices mentioned in a multi-page reply revision."""
    text = (instruction or "").strip()
    if any(kw in text for kw in ("整体", "整套", "全套", "所有页", "全部", "统一换", "全改")):
        return []
    matches: set[int] = set()
    for pat in (r"第\s*([1-9]\d*)\s*[页张]", r"\b[Pp]([1-9]\d*)\b"):
        for m in re.findall(pat, text):
            idx = int(m) - 1
            if 0 <= idx < total_pages:
                matches.add(idx)
    return sorted(matches)


def infer_dynamic_canvas(
    preset: dict[str, Any],
    instruction: str,
    current_design: dict[str, Any] | None = None,
    reference_image_path: Path | None = None,
) -> dict[str, Any]:
    """Determine target canvas dimensions from prompt keywords, saved canvas, or reference image."""
    base_canvas = dict(preset.get("canvas") or {"width": 900, "height": 1200, "scale": 2})
    scale = int(base_canvas.get("scale", 2))

    saved_canvas = (current_design or {}).get("canvas")
    has_explicit_dim = bool(re.search(r"(\d{3,4})\s*[xX×*]\s*(\d{3,4})", instruction))
    has_ratio_kw = any(
        kw in instruction
        for kw in ("横版", "横屏", "PPT", "16:9", "方图", "正方形", "1:1", "9:16", "手机壁纸", "长图")
    )
    if isinstance(saved_canvas, dict) and not has_explicit_dim and not has_ratio_kw:
        return {
            "width": int(saved_canvas.get("width", base_canvas.get("width", 900))),
            "height": int(saved_canvas.get("height", base_canvas.get("height", 1200))),
            "scale": int(saved_canvas.get("scale", scale)),
        }

    dim_match = re.search(r"(\d{3,4})\s*[xX×*]\s*(\d{3,4})", instruction)
    if dim_match:
        w = max(320, min(2560, int(dim_match.group(1))))
        h = max(320, min(2560, int(dim_match.group(2))))
        return {"width": w, "height": h, "scale": scale}

    if any(kw in instruction for kw in ("横版", "横屏", "PPT", "16:9")):
        return {"width": 1920, "height": 1080, "scale": scale}
    if any(kw in instruction for kw in ("方图", "正方形", "1:1")):
        return {"width": 1080, "height": 1080, "scale": scale}
    if any(kw in instruction for kw in ("9:16", "手机壁纸")):
        return {"width": 1080, "height": 1920, "scale": scale}
    if "长图" in instruction:
        return {"width": 1080, "height": 1600, "scale": scale}

    if reference_image_path and reference_image_path.exists():
        try:
            with Image.open(reference_image_path) as im:
                rw, rh = im.size
            ratio = rw / max(1, rh)
            if ratio >= 1.45:
                return {"width": 1920, "height": 1080, "scale": scale}
            if 0.88 <= ratio <= 1.15:
                return {"width": 1080, "height": 1080, "scale": scale}
            if ratio < 0.65:
                return {"width": 1080, "height": 1600, "scale": scale}
        except Exception:
            pass

    return {
        "width": int(base_canvas.get("width", 900)),
        "height": int(base_canvas.get("height", 1200)),
        "scale": scale,
    }


def _orchestrator_override(name: str, default: Any) -> Any:
    """Respect monkeypatches applied onto core.orchestrator in tests."""
    mod = sys.modules.get("core.orchestrator")
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return default


class MediaMixin:
    """Mixin supplying Brand Kit locking, media asset prep, HTML finalization, and VLM checks."""

    def _resolve_brand(
        self,
        explicit_id: str,
        task: dict[str, Any],
        current_design: dict[str, Any] | None,
    ) -> tuple[str, dict[str, Any] | None, str, str | None]:
        resolved_id = resolve_brand_kit_id(explicit_id, task, current_design)
        brand_kit = get_brand_kit(resolved_id) if resolved_id else None
        if brand_kit is None:
            return "", None, "", None
        brand_prompt, brand_logo = format_brand_kit_prompt(resolved_id)
        return resolved_id, brand_kit, brand_prompt, brand_logo

    def _apply_brand_to_series_dna(self, series_dna: dict[str, Any], brand_kit: dict[str, Any] | None) -> dict[str, Any]:
        return apply_brand_to_series_dna(series_dna, brand_kit) if brand_kit else series_dna

    def _finalize_freeform_html(
        self,
        html_code: str,
        brand_kit: dict[str, Any] | None,
        brand_logo: str | None,
        media_assets: dict[str, str] | None = None,
    ) -> str:
        resolved = resolve_media_assets_in_html(html_code, media_assets)
        resolved = fallback_embed_media_html(resolved, media_assets)
        return enforce_brand_html(resolved, brand_kit, brand_logo)

    async def _inspect_freeform(self, image_path: Path, topic: str) -> dict[str, Any]:
        fn = _orchestrator_override("inspect_freeform_design", inspect_freeform_design)
        return await fn(image_path, topic)

    async def _inspect_template(self, image_path: Path, design_json: dict[str, Any]) -> dict[str, Any]:
        fn = _orchestrator_override("inspect_design", inspect_design)
        return await fn(image_path, design_json)

    async def _extract_style_dna(self, ref_path: Path) -> str:
        fn = _orchestrator_override("extract_style_dna", extract_style_dna)
        return await fn(ref_path)

    async def _generate_bg_image(
        self,
        prompt: str,
        width: int,
        height: int,
        output_path: Path,
        theme: dict[str, Any] | None = None,
    ) -> Path:
        fn = _orchestrator_override("generate_background_image", generate_background_image)
        return await fn(prompt=prompt, width=width, height=height, output_path=output_path, theme=theme)
