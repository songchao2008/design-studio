"""Dynamic preset registry and async visual production orchestrator."""

from __future__ import annotations

import json
import re
import traceback
import uuid
from html import escape as html_escape
from pathlib import Path
from typing import Any

import yaml
from PIL import Image

from core.brand_kit import apply_brand_to_series_dna, format_brand_kit_prompt, get_brand_kit
from core.config import settings
from core.critic import inspect_design, inspect_freeform_design
from core.database import append_history, create_task, get_task, update_task
from core.doc_parser import (
    extract_text_from_file,
    is_document_file,
    is_tabular_file,
    parse_tabular_file,
)
from engines.team_engine import TeamWorkflowRunner
from engines.video_engine import VideoWorkflowRunner
from providers.image_provider import (
    ImageProvider,
    cutout_and_whitebg,
    generate_background_image,
    remove_watermark,
    smart_crop,
)
from providers.llm_provider import (
    deep_merge,
    generate_batch_master_template,
    generate_design_json,
    generate_freeform_html,
    generate_freeform_page_html,
    generate_freeform_series_plan,
    plan_freeform_media,
)
from providers.vlm_provider import (
    detect_subject_box,
    detect_watermark_boxes,
    extract_style_dna,
)
from renderers.export_renderer import (
    export_images_to_pdf,
    export_images_to_zip,
    export_slides_to_pptx,
)
from renderers.html_renderer import (
    HTMLRenderer,
    render_hybrid_ppt_slide,
    render_raw_html_to_png,
    resolve_media_assets_in_html,
)


def resolve_template_name(
    preset: dict[str, Any],
    design_json: dict[str, Any] | None = None,
) -> str:
    """Resolve template filename from preset.templates[style_key], default, or preset.template."""
    templates_map = preset.get("templates")
    if isinstance(templates_map, dict) and templates_map:
        style_key = str((design_json or {}).get("style_key") or "").strip()
        if style_key and isinstance(templates_map.get(style_key), str) and templates_map[style_key].strip():
            return templates_map[style_key].strip()
        default_tpl = templates_map.get("default")
        if isinstance(default_tpl, str) and default_tpl.strip():
            return default_tpl.strip()
    return str(preset.get("template") or "")


class PresetRegistry:
    """Dynamically loads and queries YAML scene presets from presets/."""

    def __init__(self, presets_dir: Path | None = None) -> None:
        self.presets_dir = (presets_dir or settings.presets_dir).resolve()

    def load_all(self) -> dict[str, dict[str, Any]]:
        """Scan presets/*.yaml and return a mapping of preset_id -> preset dict."""
        presets: dict[str, dict[str, Any]] = {}
        if not self.presets_dir.exists():
            return presets
        for yaml_file in sorted(self.presets_dir.glob("*.yaml")):
            raw = yaml_file.read_text(encoding="utf-8")
            data = yaml.safe_load(raw)
            if isinstance(data, dict) and data.get("id"):
                presets[str(data["id"])] = data
        return presets

    def list_presets(self, category: str | None = None) -> list[dict[str, Any]]:
        """List public metadata of available presets, optionally filtered by category."""
        result: list[dict[str, Any]] = []
        for preset in self.load_all().values():
            if category and preset.get("category") != category:
                continue
            templates_map = preset.get("templates")
            styles = list(templates_map.keys()) if isinstance(templates_map, dict) and templates_map else ["default"]
            result.append(
                {
                    "id": preset["id"],
                    "category": preset.get("category", ""),
                    "name": preset.get("name", preset["id"]),
                    "engine": preset.get("engine", "html"),
                    "description": preset.get("description", ""),
                    "canvas": preset.get("canvas", {}),
                    "styles": styles,
                    "required_inputs": preset.get("required_inputs", ["prompt"]),
                    "optional_inputs": preset.get("optional_inputs", []),
                }
            )
        return result

    def get_preset(self, preset_id: str) -> dict[str, Any] | None:
        """Fetch full preset configuration by ID."""
        return self.load_all().get(preset_id)


def _build_clarify_question(preset: dict[str, Any]) -> str:
    """Build a concise Chinese clarification question when the prompt is too short."""
    preset_id = preset["id"]
    if preset_id == "social_xhs_cover":
        return "请补充更具体的小红书封面信息（至少 4 个字），例如：核心主题/产品名称、目标受众、主标题卖点或希望的配色风格。"
    if preset_id == "ecom_product_hero":
        return "请补充电商主图的商品核心信息（至少 4 个字），例如：商品名称、核心卖点、促销价格以及可选本地商品图路径。"
    if preset_id == "office_ppt_beautify":
        return "请补充商业汇报 PPT 的具体内容（至少 4 个字），例如：汇报主题、核心结论观点以及关键数据指标。"
    if preset_id == "freeform_design":
        return "请补充自由创意设计的画面需求（至少 4 个字），例如：主题文案、目标视觉风格、色调与尺寸偏好。"
    if preset_id == "style_clone":
        return "请补充您希望套用到参考图风格上的全新主题/文案（至少 4 个字），并确保已传入参考图文件路径。"
    if preset_id == "social_carousel_suite":
        return "请补充多页套图的主题与核心内容（至少 4 个字），也可指定页数（默认 4~6 页），例如：制作 4 页小红书 AI 提效避坑套图。"
    if preset_id == "office_doc_to_ppt":
        return "请提供汇报主题或通过 --files / files 传入需要提炼的本地文档（.docx/.pdf/.pptx/.md/.txt），我将为您生成 16:9 原生可编辑 PPTX。"
    if preset_id == "batch_data_design":
        return "请通过 --files / files 传入 .csv 或 .xlsx 数据表格（可含 title/subtitle/price/highlight/image_path 列），并简述整批统一视觉风格，单次上限 30 行。"
    if preset_id.startswith("team_"):
        return "请提供完整的产品背景、目标人群或竞品参考图/文档信息（至少 4 个字），专家团将按调研→策略→视觉套图全链路为您协同交付。"
    if preset_id.startswith("video_"):
        return "请描述您想创作的视频画面、产品主体、镜头节奏或可选传入首帧商品图（至少 4 个字），我将为您输出分镜提示词或直接生成 MP4 视频。"
    if preset_id.startswith("img_"):
        return "请通过 --files / files 传入需要处理的本地图片路径，并简述处理要求（如比例 1:1 或要擦除的水印位置）。"
    return f"请补充关于「{preset.get('name', preset_id)}」的详细设计要求（至少 4 个字），以便为您生成高质量成品。"


def _collect_latest_files(task: dict[str, Any], explicit_files: list[str] | None) -> list[str]:
    """Use explicit files if provided; otherwise recover latest files from task history."""
    if explicit_files:
        return [f for f in explicit_files if f]
    history = task.get("history") or []
    for entry in reversed(history):
        entry_files = entry.get("files") or []
        if entry_files:
            return [str(f) for f in entry_files if f]
    return []


def _resolve_local_file(raw_path: str | None) -> Path | None:
    """Resolve a local file path relative to base_dir if needed and verify existence."""
    if not raw_path:
        return None
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = (settings.base_dir / candidate).resolve()
    if candidate.exists() and candidate.is_file():
        return candidate
    return None


def _resolve_brand_kit_id(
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


def _enforce_brand_html(html_code: str, kit: dict[str, Any] | None, logo_uri: str | None) -> str:
    """Deterministically lock brand palette, typography, logo and footer into generated HTML."""
    if not html_code or not kit:
        return html_code
    html = html_code

    # Replace the logo placeholder with the real base64 data URI.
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
            ".brand-kit-footer { display: flex; align-items: center; gap: 14px; font-size: 18px; letter-spacing: 0.06em; }\n"
            ".brand-kit-footer img { height: 42px; width: auto; display: block; }\n"
            "</style>"
        )
        lower = html.lower()
        head_close = lower.rfind("</head>")
        if head_close != -1:
            html = html[:head_close] + style + "\n" + html[head_close:]
        else:
            html = style + "\n" + html

    if signature and signature not in html:
        logo_img = (
            f'<img src="{logo_uri}" alt="品牌 Logo" class="brand-logo" />' if logo_uri else ""
        )
        footer = (
            f'<div id="brand-kit-footer" class="brand-kit-footer" style="position:absolute;'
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


_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def _slot_dimensions(aspect_ratio: str, canvas: dict[str, Any]) -> tuple[int, int]:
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


def _extract_image_attachments(raw_files: list[str]) -> list[str]:
    """Return existing local image paths from raw_files."""
    images: list[str] = []
    for raw in raw_files or []:
        candidate = _resolve_local_file(raw)
        if candidate is not None and candidate.suffix.lower() in _IMAGE_EXTENSIONS:
            images.append(str(candidate))
    return images


def _filter_existing_media_assets(raw_map: Any) -> dict[str, str]:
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
                local = _resolve_local_file(val)
                if local is not None:
                    out[k] = local.as_uri()
    return out


def _has_all_media_in_html(html_code: str, media_assets: dict[str, str] | None) -> bool:
    """Return True if media_assets is empty or at least one asset URI is present in HTML."""
    if not media_assets:
        return True
    lower = (html_code or "").lower()
    if "<img" not in lower:
        return False
    return any(uri in (html_code or "") for uri in media_assets.values() if uri)


def _fallback_embed_media_html(html_code: str, media_assets: dict[str, str] | None) -> str:
    """Inject a balanced framed image block only if LLM omitted provided media_assets."""
    if not media_assets or _has_all_media_in_html(html_code, media_assets):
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


async def _prepare_media_assets(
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
            w, h = _slot_dimensions(aspect_ratio, canvas)
            target_file = (assets_dir / f"{task_id}_v{version}{suffix}_{slot_id}.png").resolve()
            saved = await generate_background_image(
                prompt=slot_prompt,
                width=w,
                height=h,
                output_path=target_file,
            )
            resolved[slot_id] = Path(saved).resolve().as_uri()

    # Ensure uploaded user images are never dropped even if planner omitted user_file slots.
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


def _detect_target_page_indices(instruction: str, total_pages: int) -> list[int]:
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


def _infer_dynamic_canvas(
    preset: dict[str, Any],
    instruction: str,
    current_design: dict[str, Any] | None = None,
    reference_image_path: Path | None = None,
) -> dict[str, Any]:
    """Determine target canvas dimensions from prompt keywords, saved canvas, or reference image."""
    base_canvas = dict(preset.get("canvas") or {"width": 900, "height": 1200, "scale": 2})
    scale = int(base_canvas.get("scale", 2))

    # Preserve saved canvas on follow-up revisions unless explicit dimension is requested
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


def _collect_effective_instruction(
    cleaned_instruction: str,
    history: list[dict[str, Any]],
    is_revision: bool,
    current_design: dict[str, Any] | None,
) -> str:
    """Combine prior user messages when resuming from a need_input clarification."""
    if not is_revision and not current_design and len(history) > 1:
        user_msgs = [
            str(item.get("content", "")).strip()
            for item in history
            if item.get("role") == "user" and str(item.get("content", "")).strip()
        ]
        if user_msgs:
            return "；".join(user_msgs)
    return cleaned_instruction


class TaskOrchestrator:
    """Coordinates pipeline template rendering, freeform HTML synthesis, and style cloning."""

    def __init__(
        self,
        registry: PresetRegistry | None = None,
        renderer: HTMLRenderer | None = None,
        image_provider: ImageProvider | None = None,
    ) -> None:
        self.registry = registry or PresetRegistry()
        self.renderer = renderer or HTMLRenderer()
        self.image_provider = image_provider or ImageProvider()
        self.team_runner = TeamWorkflowRunner(renderer=self.renderer)
        self.video_runner = VideoWorkflowRunner()

    async def execute_task(
        self,
        task_id: str,
        instruction: str,
        files: list[str] | None = None,
        is_revision: bool = False,
        brand_kit_id: str = "",
    ) -> None:
        """Run the full design generation or revision pipeline for task_id."""
        try:
            task = await get_task(task_id)
            if task is None:
                return

            await update_task(
                task_id,
                status="running",
                clarify_question=None,
                error=None,
            )

            preset = self.registry.get_preset(task["preset_id"])
            if preset is None:
                await update_task(
                    task_id,
                    status="failed",
                    error=f"未找到预设配置：{task['preset_id']}",
                )
                return

            engine = str(preset.get("engine") or "html").strip().lower()
            video_mode = str(preset.get("video_mode") or "").strip().lower()
            cleaned_instruction = (instruction or "").strip()
            if engine != "atomic" and not (engine == "video" and video_mode in {"bgm_mix", "voiceover_mix", "subtitle_burn"}) and not is_revision and len(cleaned_instruction) < 4:
                question = _build_clarify_question(preset)
                await update_task(
                    task_id,
                    status="need_input",
                    clarify_question=question,
                )
                await append_history(
                    task_id,
                    {"role": "assistant", "type": "clarify", "content": question},
                )
                return

            current_design = task.get("design")
            history = task.get("history") or []
            active_files = _collect_latest_files(task, files)
            effective_instruction = _collect_effective_instruction(
                cleaned_instruction,
                history,
                is_revision,
                current_design,
            )

            resolved_brand_id = _resolve_brand_kit_id(brand_kit_id, task, current_design)
            brand_kit = get_brand_kit(resolved_brand_id) if resolved_brand_id else None
            if brand_kit is None:
                resolved_brand_id = ""
                brand_prompt, brand_logo = "", None
            else:
                brand_prompt, brand_logo = format_brand_kit_prompt(resolved_brand_id)

            if engine == "atomic":
                await self._execute_atomic_track(
                    task=task,
                    preset=preset,
                    effective_instruction=effective_instruction,
                    active_files=active_files,
                )
            elif engine == "multi_page":
                await self._execute_multi_page_track(
                    task=task,
                    preset=preset,
                    effective_instruction=effective_instruction,
                    active_files=active_files,
                    current_design=current_design,
                    history=history,
                    is_revision=is_revision,
                    brand_kit=brand_kit,
                    brand_prompt=brand_prompt,
                    brand_logo=brand_logo,
                )
            elif engine == "team":
                await self._execute_team_track(
                    task=task,
                    preset=preset,
                    effective_instruction=effective_instruction,
                    active_files=active_files,
                    current_design=current_design,
                    history=history,
                    is_revision=is_revision,
                )
            elif engine == "video":
                await self._execute_video_track(
                    task=task,
                    preset=preset,
                    effective_instruction=effective_instruction,
                    active_files=active_files,
                    current_design=current_design,
                    history=history,
                    is_revision=is_revision,
                )
            elif engine == "batch_data":
                await self._execute_batch_data_track(
                    task=task,
                    preset=preset,
                    effective_instruction=effective_instruction,
                    active_files=active_files,
                    current_design=current_design,
                    is_revision=is_revision,
                    brand_kit=brand_kit,
                    brand_prompt=brand_prompt,
                    brand_logo=brand_logo,
                )
            elif engine in {"freeform", "style_clone"}:
                await self._execute_creative_track(
                    task=task,
                    preset=preset,
                    engine=engine,
                    effective_instruction=effective_instruction,
                    cleaned_instruction=cleaned_instruction,
                    active_files=active_files,
                    current_design=current_design,
                    is_revision=is_revision,
                    brand_kit=brand_kit,
                    brand_prompt=brand_prompt,
                    brand_logo=brand_logo,
                )
            else:
                await self._execute_pipeline_track(
                    task=task,
                    preset=preset,
                    effective_instruction=effective_instruction,
                    active_files=active_files,
                    current_design=current_design,
                    history=history,
                    is_revision=is_revision,
                )
        except Exception as exc:
            await update_task(
                task_id,
                status="failed",
                error=f"{exc}\n{traceback.format_exc()}",
            )

    async def _execute_atomic_track(
        self,
        task: dict[str, Any],
        preset: dict[str, Any],
        effective_instruction: str,
        active_files: list[str],
    ) -> None:
        """Execute deterministic/VLM-guided atomic image operations (cutout, crop, watermark removal)."""
        task_id = task["task_id"]
        src_path = _resolve_local_file(active_files[0] if active_files else None)
        if src_path is None:
            question = "原子修图任务必须传入本地图片路径（请通过 --files / files 提供待处理图片）。"
            await update_task(
                task_id,
                status="need_input",
                clarify_question=question,
            )
            await append_history(
                task_id,
                {"role": "assistant", "type": "clarify", "content": question},
            )
            return

        atomic_op = str(preset.get("atomic_op") or "").strip().lower()
        next_version = int(task.get("version") or 0) + 1
        output_path = (settings.outputs_dir / f"{task_id}_v{next_version}.png").resolve()

        if atomic_op == "cutout_whitebg":
            white_bg = not any(k in effective_instruction for k in ("透明底", "仅抠图", "不要白底"))
            atomic_dir = (settings.outputs_dir / f"{task_id}_v{next_version}_atomic").resolve()
            res = cutout_and_whitebg(src_path, atomic_dir, white_bg=white_bg)
            primary_file = Path(res["output_file"])
            output_path.write_bytes(primary_file.read_bytes())
            saved_design: dict[str, Any] = {
                "atomic_op": atomic_op,
                "white_bg": white_bg,
                "method": res["method"],
                "cutout_path": res["cutout_path"],
                "whitebg_path": res["whitebg_path"],
            }
            critic_report = (
                f"已完成商品抠图（方式：{res['method']}）"
                + ("并合成 1200x1200 商业白底柔影精修图。" if white_bg else "并导出透明底 PNG。")
            )

        elif atomic_op == "smart_crop":
            ratio_match = re.search(r"(\d+)\s*[:：]\s*(\d+)", effective_instruction)
            if ratio_match:
                target_ratio = f"{ratio_match.group(1)}:{ratio_match.group(2)}"
            elif any(k in effective_instruction for k in ("方图", "正方形", "头像")):
                target_ratio = "1:1"
            elif any(k in effective_instruction for k in ("横屏", "横版", "宽屏")):
                target_ratio = "16:9"
            elif any(k in effective_instruction for k in ("竖屏", "壁纸")):
                target_ratio = "9:16"
            else:
                target_ratio = "3:4"

            focus_box = await detect_subject_box(src_path)
            smart_crop(src_path, target_ratio, output_path, focus_box=focus_box)
            saved_design = {
                "atomic_op": atomic_op,
                "target_ratio": target_ratio,
                "focus_box": focus_box,
            }
            critic_report = f"已定位主体边界框 {focus_box}，无损裁剪为 {target_ratio} 比例。"

        elif atomic_op == "remove_watermark":
            boxes = await detect_watermark_boxes(src_path, instruction=effective_instruction)
            remove_watermark(src_path, boxes, output_path)
            saved_design = {
                "atomic_op": atomic_op,
                "boxes": boxes,
                "erased_count": len(boxes),
            }
            if boxes:
                critic_report = f"VLM 定位到 {len(boxes)} 处水印/杂物区域，已使用 OpenCV Telea 算法无痕修复。"
            else:
                critic_report = "VLM 未检测到明显水印区域，已输出原图副本。"

        else:
            raise ValueError(f"不支持的 atomic_op：{atomic_op}")

        await update_task(
            task_id,
            status="done",
            version=next_version,
            design_json=saved_design,
            output_file=str(output_path),
            critic_report=critic_report,
            clarify_question=None,
            error=None,
        )
        await append_history(
            task_id,
            {
                "role": "assistant",
                "type": "atomic_done",
                "atomic_op": atomic_op,
                "version": next_version,
                "output_file": str(output_path),
                "critic_report": critic_report,
            },
        )

    async def _execute_creative_track(
        self,
        task: dict[str, Any],
        preset: dict[str, Any],
        engine: str,
        effective_instruction: str,
        cleaned_instruction: str,
        active_files: list[str],
        current_design: dict[str, Any] | None,
        is_revision: bool,
        brand_kit: dict[str, Any] | None = None,
        brand_prompt: str = "",
        brand_logo: str | None = None,
    ) -> None:
        """Execute freeform (live HTML+SVG) or style_clone (VLM DNA + HTML+SVG) track."""
        task_id = task["task_id"]
        system_prompt = str(preset.get("system_prompt") or "")
        if brand_prompt.strip():
            system_prompt = f"{system_prompt}\n\n{brand_prompt.strip()}"

        existing_html = str((current_design or {}).get("html") or "")
        style_dna = str((current_design or {}).get("style_dna") or "")
        ref_path: Path | None = None
        content_attachments = active_files

        if engine == "style_clone":
            ref_path = _resolve_local_file(active_files[0] if active_files else None)
            if not style_dna and ref_path is None:
                question = "请先提供需要复刻风格的参考图本地路径（通过 --files / files 传入），再由我提取视觉 DNA 并套用您的新文案。"
                await update_task(
                    task_id,
                    status="need_input",
                    clarify_question=question,
                )
                await append_history(
                    task_id,
                    {"role": "assistant", "type": "clarify", "content": question},
                )
                return

            if not style_dna or (is_revision and ref_path is not None and active_files):
                assert ref_path is not None
                style_dna = await extract_style_dna(ref_path)

            content_attachments = active_files[1:] if len(active_files) > 1 else []

        canvas = _infer_dynamic_canvas(
            preset=preset,
            instruction=effective_instruction,
            current_design=current_design,
            reference_image_path=ref_path,
        )

        next_version = int(task.get("version") or 0) + 1
        user_image_files = _extract_image_attachments(content_attachments)
        saved_slots = list((current_design or {}).get("image_slots") or [])
        saved_media = _filter_existing_media_assets((current_design or {}).get("media_assets"))

        if is_revision and saved_media and not user_image_files:
            media_assets = saved_media
            image_slots = saved_slots
        elif engine == "freeform":
            media_plan = await plan_freeform_media(
                user_prompt=effective_instruction,
                canvas=canvas,
                attached_files=user_image_files,
                brand_prompt=brand_prompt,
            )
            image_slots = list(media_plan.get("image_slots") or [])
            media_assets = await _prepare_media_assets(
                task_id=task_id,
                version=next_version,
                slots=image_slots,
                user_image_files=user_image_files,
                canvas=canvas,
                instruction=effective_instruction,
            )
        else:
            image_slots = saved_slots
            media_assets = await _prepare_media_assets(
                task_id=task_id,
                version=next_version,
                slots=None,
                user_image_files=user_image_files,
                canvas=canvas,
                instruction=effective_instruction,
            )

        if is_revision and existing_html:
            html_code = await generate_freeform_html(
                system_prompt=system_prompt,
                user_prompt=effective_instruction,
                canvas=canvas,
                style_dna=style_dna,
                current_html=existing_html,
                fix_instructions=cleaned_instruction,
                attached_files=content_attachments,
                brand_prompt=brand_prompt,
                media_assets=media_assets,
            )
        else:
            html_code = await generate_freeform_html(
                system_prompt=system_prompt,
                user_prompt=effective_instruction,
                canvas=canvas,
                style_dna=style_dna,
                attached_files=content_attachments,
                brand_prompt=brand_prompt,
                media_assets=media_assets,
            )

        output_path = (settings.outputs_dir / f"{task_id}_v{next_version}.png").resolve()

        html_code = resolve_media_assets_in_html(html_code, media_assets)
        html_code = _fallback_embed_media_html(html_code, media_assets)
        html_code = _enforce_brand_html(html_code, brand_kit, brand_logo)

        await render_raw_html_to_png(
            html_code=html_code,
            canvas=canvas,
            output_path=output_path,
            attached_files=content_attachments,
            media_assets=media_assets,
        )

        # Up to 2 rounds of VLM visual inspection & HTML/CSS self-healing
        critic_feedback_notes: list[str] = []
        for round_idx in range(2):
            inspection = await inspect_freeform_design(output_path, effective_instruction)
            feedback = str(inspection.get("feedback", "")).strip()
            if feedback:
                critic_feedback_notes.append(f"[第{round_idx + 1}轮] {feedback}")
            fix_instructions = str(inspection.get("fix_instructions") or "").strip()
            if inspection.get("passed", True) or not fix_instructions:
                break
            html_code = await generate_freeform_html(
                system_prompt=system_prompt,
                user_prompt=effective_instruction,
                canvas=canvas,
                style_dna=style_dna,
                current_html=html_code,
                fix_instructions=fix_instructions,
                attached_files=content_attachments,
                brand_prompt=brand_prompt,
                media_assets=media_assets,
            )
            html_code = resolve_media_assets_in_html(html_code, media_assets)
            html_code = _fallback_embed_media_html(html_code, media_assets)
            html_code = _enforce_brand_html(html_code, brand_kit, brand_logo)
            await render_raw_html_to_png(
                html_code=html_code,
                canvas=canvas,
                output_path=output_path,
                attached_files=content_attachments,
                media_assets=media_assets,
            )

        critic_report = "\n".join(critic_feedback_notes) if critic_feedback_notes else "自由创意质检通过"
        saved_design: dict[str, Any] = {"html": html_code, "canvas": canvas}
        if style_dna:
            saved_design["style_dna"] = style_dna
        if image_slots:
            saved_design["image_slots"] = image_slots
        if media_assets:
            saved_design["media_assets"] = media_assets
        if brand_kit:
            saved_design["brand_kit_id"] = str(brand_kit.get("id") or "")
            saved_design["brand_colors"] = dict(brand_kit.get("colors") or {})

        await update_task(
            task_id,
            status="done",
            version=next_version,
            design_json=saved_design,
            output_file=str(output_path),
            critic_report=critic_report,
            clarify_question=None,
            error=None,
        )
        await append_history(
            task_id,
            {
                "role": "assistant",
                "type": "render_done",
                "engine": engine,
                "version": next_version,
                "output_file": str(output_path),
                "critic_report": critic_report,
            },
        )

    async def _execute_video_track(
        self,
        task: dict[str, Any],
        preset: dict[str, Any],
        effective_instruction: str,
        active_files: list[str],
        current_design: dict[str, Any] | None,
        history: list[dict[str, Any]],
        is_revision: bool,
    ) -> None:
        """Execute dual-mode or BGM-mix video creation workflow (prompt_pack, api_generate, bgm_mix)."""
        task_id = task["task_id"]
        next_version = int(task.get("version") or 0) + 1
        try:
            result = await self.video_runner.run(
                task_id=task_id,
                version=next_version,
                preset=preset,
                instruction=effective_instruction,
                active_files=active_files,
                current_design=current_design,
                history=history,
                is_revision=is_revision,
            )
        except ValueError as exc:
            if str(exc) == "missing_video_file":
                question = "视频配乐/配音混音任务必须传入本地视频文件路径（如 .mp4，请通过 --files / files 提供），并可附加旁白台词、BGM 风格要求或外部音频（.mp3/.wav）。"
                await update_task(
                    task_id,
                    status="need_input",
                    clarify_question=question,
                )
                await append_history(
                    task_id,
                    {"role": "assistant", "type": "clarify", "content": question},
                )
                return
            raise

        saved_design = result["design_json"]
        primary_output = result["primary_output"]
        critic_report = result["critic_report"]

        await update_task(
            task_id,
            status="done",
            version=next_version,
            design_json=saved_design,
            output_file=primary_output,
            critic_report=critic_report,
            clarify_question=None,
            error=None,
        )
        await append_history(
            task_id,
            {
                "role": "assistant",
                "type": "render_done",
                "engine": "video",
                "video_mode": saved_design.get("video_mode"),
                "version": next_version,
                "output_file": primary_output,
                "prompt_file": saved_design.get("prompt_file"),
                "keyframe_file": saved_design.get("keyframe_file"),
                "bgm_file": saved_design.get("bgm_file"),
                "voiceover_file": saved_design.get("voiceover_file"),
                "subtitle_ass_file": saved_design.get("subtitle_ass_file"),
                "subtitle_srt_file": saved_design.get("subtitle_srt_file"),
                "video_generation": saved_design.get("video_generation", {}),
                "bgm_generation": saved_design.get("bgm_generation", {}),
                "tts_generation": saved_design.get("tts_generation", {}),
                "critic_report": critic_report,
            },
        )

    async def _execute_team_track(
        self,
        task: dict[str, Any],
        preset: dict[str, Any],
        effective_instruction: str,
        active_files: list[str],
        current_design: dict[str, Any] | None,
        history: list[dict[str, Any]],
        is_revision: bool,
    ) -> None:
        """Execute sequential multi-role expert team track (Research -> Strategy -> Visual Suite)."""
        task_id = task["task_id"]
        next_version = int(task.get("version") or 0) + 1
        result = await self.team_runner.run(
            task_id=task_id,
            version=next_version,
            preset=preset,
            instruction=effective_instruction,
            active_files=active_files,
            current_design=current_design,
            history=history,
            is_revision=is_revision,
        )

        saved_design = result["design_json"]
        primary_output = result["primary_output"]
        critic_report = result["critic_report"]

        await update_task(
            task_id,
            status="done",
            version=next_version,
            design_json=saved_design,
            output_file=primary_output,
            critic_report=critic_report,
            clarify_question=None,
            error=None,
        )
        await append_history(
            task_id,
            {
                "role": "assistant",
                "type": "render_done",
                "engine": "team",
                "version": next_version,
                "output_file": primary_output,
                "report_file": result["report_file"],
                "team_trace": saved_design.get("team_trace", []),
                "output_files": saved_design.get("output_files", {}),
                "critic_report": critic_report,
            },
        )

    async def _execute_multi_page_track(
        self,
        task: dict[str, Any],
        preset: dict[str, Any],
        effective_instruction: str,
        active_files: list[str],
        current_design: dict[str, Any] | None,
        history: list[dict[str, Any]],
        is_revision: bool,
        brand_kit: dict[str, Any] | None = None,
        brand_prompt: str = "",
        brand_logo: str | None = None,
    ) -> None:
        """Execute multi-page suite generation (template or freeform render_mode)."""
        render_mode = str(preset.get("render_mode") or "template").strip().lower()
        if render_mode == "freeform":
            await self._execute_freeform_multi_page_track(
                task=task,
                preset=preset,
                effective_instruction=effective_instruction,
                active_files=active_files,
                current_design=current_design,
                is_revision=is_revision,
                brand_kit=brand_kit,
                brand_prompt=brand_prompt,
                brand_logo=brand_logo,
            )
            return
        if render_mode == "hybrid_freeform":
            await self._execute_hybrid_ppt_track(
                task=task,
                preset=preset,
                effective_instruction=effective_instruction,
                active_files=active_files,
                current_design=current_design,
                is_revision=is_revision,
                brand_kit=brand_kit,
                brand_prompt=brand_prompt,
                brand_logo=brand_logo,
            )
            return

        task_id = task["task_id"]
        doc_snippets: list[str] = []
        for raw_file in active_files:
            candidate = _resolve_local_file(raw_file)
            if candidate is not None and is_document_file(candidate):
                extracted = extract_text_from_file(candidate, max_chars=12000)
                if extracted:
                    doc_snippets.append(f"【文档：{candidate.name}】\n{extracted}")

        llm_instruction = effective_instruction
        if doc_snippets:
            llm_instruction = (
                f"{effective_instruction}\n\n"
                "以下是用户附带的原始文档内容，请从中提炼结构化大纲、关键观点与核心数据指标：\n\n"
                + "\n\n".join(doc_snippets)
            )

        clean_current_design = None
        if isinstance(current_design, dict):
            clean_current_design = {
                k: v for k, v in current_design.items() if k != "output_files"
            }

        design_json = await generate_design_json(
            preset=preset,
            instruction=llm_instruction,
            current_design=clean_current_design,
            history=history,
            is_revision=is_revision,
        )

        shared_theme = design_json.get("theme") if isinstance(design_json.get("theme"), dict) else {}
        preset_theme = preset.get("theme") if isinstance(preset.get("theme"), dict) else {}
        if preset_theme:
            shared_theme = deep_merge(preset_theme, shared_theme)
        raw_pages = design_json.get("pages")
        if not isinstance(raw_pages, list) or not raw_pages:
            raw_pages = [design_json]

        export_format = str(preset.get("export_format") or "zip_and_pdf").strip().lower()
        if export_format == "pptx":
            # Hard guarantee: cover first, closing last, zero adjacent layout collisions.
            from renderers.pptx_renderer import normalize_ppt_pages

            raw_pages = normalize_ppt_pages([dict(p) if isinstance(p, dict) else {"title": str(p)} for p in raw_pages])

        total_pages = len(raw_pages)
        next_version = int(task.get("version") or 0) + 1
        normalized_pages: list[dict[str, Any]] = []
        page_pngs: list[Path] = []
        critic_notes: list[str] = []

        for idx, raw_page in enumerate(raw_pages, start=1):
            page_dict = dict(raw_page) if isinstance(raw_page, dict) else {"title": str(raw_page)}
            page_dict.setdefault("page_no", idx)
            page_dict.setdefault("page_indicator", f"{idx:02d} / {total_pages:02d}")

            page_layout = str(page_dict.get("layout") or page_dict.get("page_layout") or "").strip().lower()
            if not page_dict.get("style_key") and page_layout:
                page_dict["style_key"] = page_layout

            render_design = dict(page_dict)
            if shared_theme:
                render_design["theme"] = deep_merge(shared_theme, render_design.get("theme") or {})

            resolved_template = resolve_template_name(preset, render_design)
            page_png = (settings.outputs_dir / f"{task_id}_v{next_version}_p{idx}.png").resolve()
            await self.renderer.render_to_png(
                preset=preset,
                design_json=render_design,
                output_path=page_png,
                template_override=resolved_template,
            )

            # Inspect cover page (page 1) and auto-patch once if VLM detects layout overflow
            if idx == 1:
                inspection = await inspect_design(page_png, render_design)
                feedback = str(inspection.get("feedback", "")).strip()
                if feedback:
                    critic_notes.append(f"[首页质检] {feedback}")
                patch = inspection.get("patch") or {}
                if not inspection.get("passed", True) and isinstance(patch, dict) and patch:
                    render_design = deep_merge(render_design, patch)
                    for patched_key in patch:
                        if patched_key != "theme":
                            page_dict[patched_key] = render_design[patched_key]
                    resolved_template = resolve_template_name(preset, render_design)
                    await self.renderer.render_to_png(
                        preset=preset,
                        design_json=render_design,
                        output_path=page_png,
                        template_override=resolved_template,
                    )

            normalized_pages.append(page_dict)
            page_pngs.append(page_png)

        export_format = str(preset.get("export_format") or "zip_and_pdf").strip().lower()
        output_files: dict[str, Any] = {
            "pngs": [str(p) for p in page_pngs],
        }

        if export_format == "pptx":
            pptx_path = (settings.outputs_dir / f"{task_id}_v{next_version}.pptx").resolve()
            export_slides_to_pptx(
                slides_data=normalized_pages,
                bg_images=None,
                output_pptx=pptx_path,
                theme=shared_theme,
            )
            primary_output = pptx_path
            output_files["pptx"] = str(pptx_path)
        else:
            pdf_path = (settings.outputs_dir / f"{task_id}_v{next_version}.pdf").resolve()
            zip_path = (settings.outputs_dir / f"{task_id}_v{next_version}.zip").resolve()
            export_images_to_pdf(page_pngs, pdf_path)
            export_images_to_zip([*page_pngs, pdf_path], zip_path)
            primary_output = zip_path
            output_files["pdf"] = str(pdf_path)
            output_files["zip"] = str(zip_path)

        saved_design: dict[str, Any] = {
            "theme": shared_theme,
            "pages": normalized_pages,
            "output_files": output_files,
        }
        critic_report = "\n".join(critic_notes) if critic_notes else f"多页套图生成与质检完成（共 {total_pages} 页）"

        await update_task(
            task_id,
            status="done",
            version=next_version,
            design_json=saved_design,
            output_file=str(primary_output),
            critic_report=critic_report,
            clarify_question=None,
            error=None,
        )
        await append_history(
            task_id,
            {
                "role": "assistant",
                "type": "render_done",
                "engine": "multi_page",
                "version": next_version,
                "output_file": str(primary_output),
                "output_files": output_files,
                "page_count": total_pages,
                "critic_report": critic_report,
            },
        )

    async def _execute_freeform_multi_page_track(
        self,
        task: dict[str, Any],
        preset: dict[str, Any],
        effective_instruction: str,
        active_files: list[str],
        current_design: dict[str, Any] | None,
        is_revision: bool,
        brand_kit: dict[str, Any] | None = None,
        brand_prompt: str = "",
        brand_logo: str | None = None,
    ) -> None:
        """Execute freeform multi-page suite: series DNA planning + bespoke per-page HTML/SVG + VLM self-healing."""
        task_id = task["task_id"]
        canvas = preset.get("canvas") or {"width": 900, "height": 1200, "scale": 2}
        next_version = int(task.get("version") or 0) + 1
        plan_system_prompt = str(preset.get("system_prompt") or "")
        if brand_prompt.strip():
            plan_system_prompt = f"{plan_system_prompt}\n\n{brand_prompt.strip()}"

        doc_snippets: list[str] = []
        image_attachments: list[str] = []
        for raw_file in active_files:
            candidate = _resolve_local_file(raw_file)
            if candidate is None:
                continue
            if is_document_file(candidate):
                extracted = extract_text_from_file(candidate, max_chars=12000)
                if extracted:
                    doc_snippets.append(f"【文档：{candidate.name}】\n{extracted}")
            elif candidate.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                image_attachments.append(str(candidate))

        llm_instruction = effective_instruction
        if doc_snippets:
            llm_instruction = (
                f"{effective_instruction}\n\n"
                "以下是用户附带的参考文档内容：\n\n"
                + "\n\n".join(doc_snippets)
            )

        prev_design = current_design if isinstance(current_design, dict) else {}
        prev_pages = prev_design.get("pages") if isinstance(prev_design.get("pages"), list) else []
        prev_htmls = prev_design.get("page_htmls") if isinstance(prev_design.get("page_htmls"), list) else []
        prev_pngs = ((prev_design.get("output_files") or {}).get("pngs") or []) if isinstance(prev_design, dict) else []

        target_indices: list[int] = []
        is_targeted_page_revision = False
        if is_revision and prev_pages and len(prev_htmls) == len(prev_pages):
            target_indices = _detect_target_page_indices(effective_instruction, len(prev_pages))
            if target_indices:
                is_targeted_page_revision = True

        if is_targeted_page_revision:
            series_dna = prev_design.get("series_dna") or {}
            pages = [dict(p) for p in prev_pages]
        else:
            prev_plan = None
            if is_revision and prev_pages:
                prev_plan = {"series_dna": prev_design.get("series_dna") or {}, "pages": prev_pages}
            plan = await generate_freeform_series_plan(
                system_prompt=plan_system_prompt,
                user_prompt=llm_instruction,
                canvas=canvas,
                current_plan=prev_plan,
                feedback=effective_instruction if is_revision else "",
                brand_prompt=brand_prompt,
                attached_files=image_attachments,
            )
            series_dna = plan.get("series_dna") or {}
            pages = [dict(p) if isinstance(p, dict) else {"title": str(p)} for p in (plan.get("pages") or [])]

        if brand_kit:
            series_dna = apply_brand_to_series_dna(series_dna, brand_kit)

        prev_media_list = prev_design.get("page_media_assets") if isinstance(prev_design.get("page_media_assets"), list) else []
        total_pages = len(pages)
        page_htmls: list[str] = []
        page_pngs: list[Path] = []
        page_media_list: list[dict[str, str]] = []
        critic_notes: list[str] = []

        for idx, page_spec in enumerate(pages):
            page_no = int(page_spec.get("page_no") or (idx + 1))
            page_spec["page_no"] = page_no
            page_png = (settings.outputs_dir / f"{task_id}_v{next_version}_p{page_no}.png").resolve()
            saved_page_media = _filter_existing_media_assets(prev_media_list[idx] if idx < len(prev_media_list) else {})

            if is_targeted_page_revision and idx not in target_indices:
                reused_html = str(prev_htmls[idx])
                old_png = Path(prev_pngs[idx]) if idx < len(prev_pngs) else None
                if old_png and old_png.exists():
                    page_png.parent.mkdir(parents=True, exist_ok=True)
                    page_png.write_bytes(old_png.read_bytes())
                else:
                    await render_raw_html_to_png(
                        html_code=reused_html,
                        canvas=canvas,
                        output_path=page_png,
                        attached_files=image_attachments,
                        media_assets=saved_page_media,
                    )
                page_htmls.append(reused_html)
                page_pngs.append(page_png)
                page_media_list.append(saved_page_media)
                critic_notes.append(f"[P{page_no}] 局部修改未涉及本页，沿用既有自由版式与成图。")
                continue

            if is_revision and saved_page_media:
                page_media = saved_page_media
            else:
                page_slots = page_spec.get("image_slots") if isinstance(page_spec.get("image_slots"), list) else []
                page_media = await _prepare_media_assets(
                    task_id=task_id,
                    version=next_version,
                    slots=page_slots,
                    user_image_files=image_attachments,
                    canvas=canvas,
                    instruction=f"{page_spec.get('title', '')} {page_spec.get('subtitle', '')}".strip(),
                    suffix=f"_p{page_no}",
                )

            old_html = str(prev_htmls[idx]) if (is_targeted_page_revision and idx < len(prev_htmls)) else ""
            fix_hint = effective_instruction if is_targeted_page_revision else ""
            print(f"[freeform_multi_page] Generating P{page_no}/{total_pages} ({page_spec.get('layout_archetype', '')})...", flush=True)
            html_code = await generate_freeform_page_html(
                series_dna=series_dna,
                page_spec=page_spec,
                total_pages=total_pages,
                canvas=canvas,
                current_html=old_html,
                fix_instructions=fix_hint,
                attached_files=image_attachments,
                brand_prompt=brand_prompt,
                media_assets=page_media,
            )
            html_code = resolve_media_assets_in_html(html_code, page_media)
            html_code = _fallback_embed_media_html(html_code, page_media)
            html_code = _enforce_brand_html(html_code, brand_kit, brand_logo)
            await render_raw_html_to_png(
                html_code=html_code,
                canvas=canvas,
                output_path=page_png,
                attached_files=image_attachments,
                media_assets=page_media,
            )

            # VLM inspection & self-healing loop (1-2 rounds per page, resilient on VLM timeout)
            vlm_topic = (
                f"第 {page_no}/{total_pages} 页《{page_spec.get('title', '')}》"
                f"（版式：{page_spec.get('layout_archetype', '')}，需保持全套视觉规范一致且文字零溢出重叠）"
            )
            for round_idx in range(1):
                print(f"[freeform_multi_page] VLM inspecting P{page_no} (round {round_idx + 1})...", flush=True)
                try:
                    inspection = await inspect_freeform_design(page_png, vlm_topic)
                except Exception as exc:
                    critic_notes.append(f"[P{page_no} 第{round_idx + 1}轮] VLM 质检跳过（{exc}）")
                    break
                feedback = str(inspection.get("feedback", "")).strip()
                if feedback:
                    critic_notes.append(f"[P{page_no} 第{round_idx + 1}轮] {feedback}")
                fix_instructions = str(inspection.get("fix_instructions", "")).strip()
                if inspection.get("passed", True) or not fix_instructions:
                    break
                print(f"[freeform_multi_page] Self-healing P{page_no}: {fix_instructions[:60]}...", flush=True)
                html_code = await generate_freeform_page_html(
                    series_dna=series_dna,
                    page_spec=page_spec,
                    total_pages=total_pages,
                    canvas=canvas,
                    current_html=html_code,
                    fix_instructions=fix_instructions,
                    attached_files=image_attachments,
                    brand_prompt=brand_prompt,
                    media_assets=page_media,
                )
                html_code = resolve_media_assets_in_html(html_code, page_media)
                html_code = _fallback_embed_media_html(html_code, page_media)
                html_code = _enforce_brand_html(html_code, brand_kit, brand_logo)
                await render_raw_html_to_png(
                    html_code=html_code,
                    canvas=canvas,
                    output_path=page_png,
                    attached_files=image_attachments,
                    media_assets=page_media,
                )

            page_htmls.append(html_code)
            page_pngs.append(page_png)
            page_media_list.append(page_media)

        pdf_path = (settings.outputs_dir / f"{task_id}_v{next_version}.pdf").resolve()
        zip_path = (settings.outputs_dir / f"{task_id}_v{next_version}.zip").resolve()
        export_images_to_pdf(page_pngs, pdf_path)
        export_images_to_zip([*page_pngs, pdf_path], zip_path)

        output_files: dict[str, Any] = {
            "pngs": [str(p) for p in page_pngs],
            "pdf": str(pdf_path),
            "zip": str(zip_path),
        }
        saved_design: dict[str, Any] = {
            "render_mode": "freeform",
            "series_dna": series_dna,
            "pages": pages,
            "page_htmls": page_htmls,
            "page_media_assets": page_media_list,
            "output_files": output_files,
        }
        if brand_kit:
            saved_design["brand_kit_id"] = str(brand_kit.get("id") or "")
            saved_design["brand_colors"] = dict(brand_kit.get("colors") or {})
        critic_report = "\n".join(critic_notes) if critic_notes else f"自由多页套图生成与逐页质检完成（共 {total_pages} 页）"

        await update_task(
            task_id,
            status="done",
            version=next_version,
            design_json=saved_design,
            output_file=str(zip_path),
            critic_report=critic_report,
            clarify_question=None,
            error=None,
        )
        await append_history(
            task_id,
            {
                "role": "assistant",
                "type": "render_done",
                "engine": "multi_page",
                "render_mode": "freeform",
                "version": next_version,
                "output_file": str(zip_path),
                "output_files": output_files,
                "page_count": total_pages,
                "critic_report": critic_report,
            },
        )

    async def _execute_hybrid_ppt_track(
        self,
        task: dict[str, Any],
        preset: dict[str, Any],
        effective_instruction: str,
        active_files: list[str],
        current_design: dict[str, Any] | None,
        is_revision: bool,
        brand_kit: dict[str, Any] | None = None,
        brand_prompt: str = "",
        brand_logo: str | None = None,
    ) -> None:
        """Hybrid freeform deck: industry-adaptive HTML/SVG visuals + 1:1 native editable text layer."""
        task_id = task["task_id"]
        canvas = {
            "width": 1280,
            "height": 720,
            "scale": int((preset.get("canvas") or {}).get("scale", 2) or 2),
        }
        next_version = int(task.get("version") or 0) + 1

        doc_snippets: list[str] = []
        image_attachments: list[str] = []
        for raw_file in active_files:
            candidate = _resolve_local_file(raw_file)
            if candidate is None:
                continue
            if is_document_file(candidate):
                extracted = extract_text_from_file(candidate, max_chars=12000)
                if extracted:
                    doc_snippets.append(f"【文档：{candidate.name}】\n{extracted}")
            elif candidate.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                image_attachments.append(str(candidate))

        llm_instruction = effective_instruction
        if doc_snippets:
            llm_instruction = (
                f"{effective_instruction}\n\n"
                "以下是用户附带的参考文档内容：\n\n"
                + "\n\n".join(doc_snippets)
            )

        prev_design = current_design if isinstance(current_design, dict) else {}
        prev_pages = prev_design.get("pages") if isinstance(prev_design.get("pages"), list) else []
        prev_htmls = prev_design.get("page_htmls") if isinstance(prev_design.get("page_htmls"), list) else []
        prev_blocks = (
            prev_design.get("page_text_blocks")
            if isinstance(prev_design.get("page_text_blocks"), list)
            else []
        )
        prev_outputs = prev_design.get("output_files") if isinstance(prev_design.get("output_files"), dict) else {}
        prev_pngs = prev_outputs.get("pngs") or []
        prev_bgs = prev_outputs.get("bgs") or []

        target_indices: list[int] = []
        is_targeted_page_revision = False
        if is_revision and prev_pages and len(prev_htmls) == len(prev_pages):
            target_indices = _detect_target_page_indices(effective_instruction, len(prev_pages))
            if target_indices:
                is_targeted_page_revision = True

        if is_targeted_page_revision:
            series_dna = prev_design.get("series_dna") or {}
            pages = [dict(p) for p in prev_pages]
        else:
            prev_plan = None
            if is_revision and prev_pages:
                prev_plan = {"series_dna": prev_design.get("series_dna") or {}, "pages": prev_pages}
            print("[hybrid_ppt] Planning industry-adaptive visual DNA (16:9)...", flush=True)
            plan = await generate_freeform_series_plan(
                system_prompt=str(preset.get("system_prompt") or "") + (f"\n\n{brand_prompt.strip()}" if brand_prompt.strip() else ""),
                user_prompt=llm_instruction,
                canvas=canvas,
                current_plan=prev_plan,
                feedback=effective_instruction if is_revision else "",
                deck_mode=True,
                brand_prompt=brand_prompt,
                attached_files=image_attachments,
            )
            series_dna = plan.get("series_dna") or {}
            pages = [dict(p) if isinstance(p, dict) else {"title": str(p)} for p in (plan.get("pages") or [])]

        if brand_kit:
            series_dna = apply_brand_to_series_dna(series_dna, brand_kit)

        prev_media_list = prev_design.get("page_media_assets") if isinstance(prev_design.get("page_media_assets"), list) else []
        total_pages = len(pages)
        page_htmls: list[str] = []
        page_pngs: list[Path] = []
        page_bgs: list[Path] = []
        page_media_list: list[dict[str, str]] = []
        page_text_blocks: list[list[dict[str, Any]]] = []
        critic_notes: list[str] = []

        for idx, page_spec in enumerate(pages):
            page_no = int(page_spec.get("page_no") or (idx + 1))
            page_spec["page_no"] = page_no
            preview_png = (settings.outputs_dir / f"{task_id}_v{next_version}_p{page_no}.png").resolve()
            bg_png = (settings.outputs_dir / f"{task_id}_v{next_version}_p{page_no}_bg.png").resolve()
            saved_page_media = _filter_existing_media_assets(prev_media_list[idx] if idx < len(prev_media_list) else {})

            if is_targeted_page_revision and idx not in target_indices:
                reused_html = str(prev_htmls[idx])
                for sources, target in ((prev_pngs, preview_png), (prev_bgs, bg_png)):
                    src = Path(sources[idx]) if idx < len(sources) else None
                    if src and src.exists():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(src.read_bytes())
                if bg_png.exists():
                    blocks = [dict(b) for b in prev_blocks[idx]] if idx < len(prev_blocks) else []
                else:
                    blocks = await render_hybrid_ppt_slide(
                        html_content=reused_html,
                        preview_png_path=preview_png,
                        bg_png_path=bg_png,
                        width=canvas["width"],
                        height=canvas["height"],
                        scale=canvas["scale"],
                        attached_files=image_attachments,
                        media_assets=saved_page_media,
                    )
                page_htmls.append(reused_html)
                page_pngs.append(preview_png)
                page_bgs.append(bg_png)
                page_media_list.append(saved_page_media)
                page_text_blocks.append(blocks)
                critic_notes.append(f"[P{page_no}] 局部修改未涉及本页，沿用既有双层资产。")
                continue

            if is_revision and saved_page_media:
                page_media = saved_page_media
            else:
                page_slots = page_spec.get("image_slots") if isinstance(page_spec.get("image_slots"), list) else []
                page_media = await _prepare_media_assets(
                    task_id=task_id,
                    version=next_version,
                    slots=page_slots,
                    user_image_files=image_attachments,
                    canvas=canvas,
                    instruction=f"{page_spec.get('title', '')} {page_spec.get('subtitle', '')}".strip(),
                    suffix=f"_p{page_no}",
                )

            old_html = str(prev_htmls[idx]) if (is_targeted_page_revision and idx < len(prev_htmls)) else ""
            fix_hint = effective_instruction if is_targeted_page_revision else ""
            print(
                f"[hybrid_ppt] Generating P{page_no}/{total_pages} "
                f"({page_spec.get('layout_archetype', '')})...",
                flush=True,
            )
            html_code = await generate_freeform_page_html(
                series_dna=series_dna,
                page_spec=page_spec,
                total_pages=total_pages,
                canvas=canvas,
                current_html=old_html,
                fix_instructions=fix_hint,
                attached_files=image_attachments,
                deck_mode=True,
                brand_prompt=brand_prompt,
                media_assets=page_media,
            )
            html_code = resolve_media_assets_in_html(html_code, page_media)
            html_code = _fallback_embed_media_html(html_code, page_media)
            html_code = _enforce_brand_html(html_code, brand_kit, brand_logo)
            await render_raw_html_to_png(
                html_code=html_code,
                canvas=canvas,
                output_path=preview_png,
                attached_files=image_attachments,
                media_assets=page_media,
            )

            vlm_topic = (
                f"第 {page_no}/{total_pages} 页 16:9 发布会级 PPT《{page_spec.get('title', '')}》"
                f"（版式：{page_spec.get('layout_archetype', '')}；需全套视觉统一、文字零溢出重叠、元素不出血）"
            )
            for round_idx in range(1):
                print(f"[hybrid_ppt] VLM inspecting P{page_no} (round {round_idx + 1})...", flush=True)
                try:
                    inspection = await inspect_freeform_design(preview_png, vlm_topic)
                except Exception as exc:
                    critic_notes.append(f"[P{page_no} 第{round_idx + 1}轮] VLM 质检跳过（{exc}）")
                    break
                feedback = str(inspection.get("feedback", "")).strip()
                if feedback:
                    critic_notes.append(f"[P{page_no} 第{round_idx + 1}轮] {feedback}")
                fix_instructions = str(inspection.get("fix_instructions", "")).strip()
                if inspection.get("passed", True) or not fix_instructions:
                    break
                print(f"[hybrid_ppt] Self-healing P{page_no}: {fix_instructions[:60]}...", flush=True)
                html_code = await generate_freeform_page_html(
                    series_dna=series_dna,
                    page_spec=page_spec,
                    total_pages=total_pages,
                    canvas=canvas,
                    current_html=html_code,
                    fix_instructions=fix_instructions,
                    attached_files=image_attachments,
                    deck_mode=True,
                    brand_prompt=brand_prompt,
                    media_assets=page_media,
                )
                html_code = resolve_media_assets_in_html(html_code, page_media)
                html_code = _fallback_embed_media_html(html_code, page_media)
                html_code = _enforce_brand_html(html_code, brand_kit, brand_logo)
                await render_raw_html_to_png(
                    html_code=html_code,
                    canvas=canvas,
                    output_path=preview_png,
                    attached_files=image_attachments,
                    media_assets=page_media,
                )

            print(f"[hybrid_ppt] Extracting text layer P{page_no}...", flush=True)
            text_blocks = await render_hybrid_ppt_slide(
                html_content=html_code,
                preview_png_path=preview_png,
                bg_png_path=bg_png,
                width=canvas["width"],
                height=canvas["height"],
                scale=canvas["scale"],
                attached_files=image_attachments,
                media_assets=page_media,
            )
            if len(text_blocks) < 2:
                critic_notes.append(f"[P{page_no}] 警告：仅提取到 {len(text_blocks)} 个可编辑文本块，请检查是否把文字画入 SVG。")
            print(f"[hybrid_ppt] P{page_no} native text blocks: {len(text_blocks)}", flush=True)

            page_htmls.append(html_code)
            page_pngs.append(preview_png)
            page_bgs.append(bg_png)
            page_media_list.append(page_media)
            page_text_blocks.append(text_blocks)

        from renderers.pptx_renderer import export_hybrid_slides_to_pptx

        pptx_path = (settings.outputs_dir / f"{task_id}_v{next_version}.pptx").resolve()
        export_hybrid_slides_to_pptx(
            slides_assets=[
                {"bg_png_path": page_bgs[i], "text_blocks": page_text_blocks[i]}
                for i in range(total_pages)
            ],
            output_path=pptx_path,
            canvas_w=canvas["width"],
            canvas_h=canvas["height"],
        )

        output_files: dict[str, Any] = {
            "pptx": str(pptx_path),
            "pngs": [str(p) for p in page_pngs],
            "bgs": [str(p) for p in page_bgs],
        }
        saved_design: dict[str, Any] = {
            "render_mode": "hybrid_freeform",
            "canvas": canvas,
            "series_dna": series_dna,
            "pages": pages,
            "page_htmls": page_htmls,
            "page_media_assets": page_media_list,
            "page_text_blocks": page_text_blocks,
            "output_files": output_files,
        }
        if brand_kit:
            saved_design["brand_kit_id"] = str(brand_kit.get("id") or "")
            saved_design["brand_colors"] = dict(brand_kit.get("colors") or {})
        block_total = sum(len(b) for b in page_text_blocks)
        critic_report = "\n".join(critic_notes) if critic_notes else (
            f"混合自由轨生成完成（{total_pages} 页，共 {block_total} 个原生可编辑文本框）"
        )

        await update_task(
            task_id,
            status="done",
            version=next_version,
            design_json=saved_design,
            output_file=str(pptx_path),
            critic_report=critic_report,
            clarify_question=None,
            error=None,
        )
        await append_history(
            task_id,
            {
                "role": "assistant",
                "type": "render_done",
                "engine": "multi_page",
                "render_mode": "hybrid_freeform",
                "version": next_version,
                "output_file": str(pptx_path),
                "output_files": output_files,
                "page_count": total_pages,
                "critic_report": critic_report,
            },
        )

    async def _execute_pipeline_track(
        self,
        task: dict[str, Any],
        preset: dict[str, Any],
        effective_instruction: str,
        active_files: list[str],
        current_design: dict[str, Any] | None,
        history: list[dict[str, Any]],
        is_revision: bool,
    ) -> None:
        """Execute deterministic YAML + Jinja2 template rendering track."""
        task_id = task["task_id"]
        design_json = await generate_design_json(
            preset=preset,
            instruction=effective_instruction,
            current_design=current_design,
            history=history,
            is_revision=is_revision,
        )

        canvas = preset.get("canvas") or {"width": 900, "height": 1200}
        width = int(canvas.get("width", 900))
        height = int(canvas.get("height", 1200))

        bg_path: Path | None = None
        bg_prompt = str(design_json.get("background_prompt") or design_json.get("visual_prompt") or "").strip()
        if bg_prompt:
            bg_target = (settings.outputs_dir / f"{task_id}_bg.png").resolve()
            bg_path = await generate_background_image(
                prompt=bg_prompt,
                width=width,
                height=height,
                output_path=bg_target,
                theme=design_json.get("theme"),
            )

        product_path: Path | None = None
        if active_files:
            candidate = _resolve_local_file(active_files[0])
            if candidate is not None:
                product_path = await self.image_provider.remove_background(
                    image_path=candidate,
                    output_dir=settings.outputs_dir,
                    task_id=task_id,
                )

        next_version = int(task.get("version") or 0) + 1
        output_path = (settings.outputs_dir / f"{task_id}_v{next_version}.png").resolve()
        resolved_template = resolve_template_name(preset, design_json)

        await self.renderer.render_to_png(
            preset=preset,
            design_json=design_json,
            output_path=output_path,
            background_image_path=bg_path,
            product_image_path=product_path,
            template_override=resolved_template,
        )

        # VLM visual inspection loop (up to 2 correction rounds)
        critic_feedback_notes: list[str] = []
        for round_idx in range(2):
            inspection = await inspect_design(output_path, design_json)
            feedback = str(inspection.get("feedback", "")).strip()
            if feedback:
                critic_feedback_notes.append(f"[第{round_idx + 1}轮] {feedback}")
            patch = inspection.get("patch") or {}
            if inspection.get("passed", True) or not isinstance(patch, dict) or not patch:
                break
            design_json = deep_merge(design_json, patch)
            resolved_template = resolve_template_name(preset, design_json)
            await self.renderer.render_to_png(
                preset=preset,
                design_json=design_json,
                output_path=output_path,
                background_image_path=bg_path,
                product_image_path=product_path,
                template_override=resolved_template,
            )

        critic_report = "\n".join(critic_feedback_notes) if critic_feedback_notes else "质检通过"

        await update_task(
            task_id,
            status="done",
            version=next_version,
            design_json=design_json,
            output_file=str(output_path),
            critic_report=critic_report,
            clarify_question=None,
            error=None,
        )
        await append_history(
            task_id,
            {
                "role": "assistant",
                "type": "render_done",
                "version": next_version,
                "output_file": str(output_path),
                "critic_report": critic_report,
            },
        )

    async def repurpose_task(
        self,
        source_task_id: str,
        target_formats: list[str],
    ) -> dict[str, Any]:
        """Repurpose a finished design task across multiple aspect ratios locked to its DNA & copy."""
        source_task = await get_task(source_task_id)
        if source_task is None:
            raise FileNotFoundError(f"原任务不存在：{source_task_id}")
        if source_task.get("status") != "done" or not isinstance(source_task.get("design"), dict):
            raise ValueError(
                f"原任务 {source_task_id} 尚未完成或缺少设计数据（当前状态：{source_task.get('status')}）"
            )

        parsed_targets = _parse_repurpose_formats(target_formats)
        source_design: dict[str, Any] = source_task["design"]
        source_history = source_task.get("history") or []
        source_user_msgs = [
            str(entry.get("content", "")).strip()
            for entry in source_history
            if entry.get("role") == "user" and str(entry.get("content", "")).strip()
        ]
        source_instruction = "；".join(source_user_msgs) or f"复刻任务 {source_task_id} 的核心视觉与文案"

        resolved_brand_id = _resolve_brand_kit_id("", source_task, source_design)
        brand_kit = get_brand_kit(resolved_brand_id) if resolved_brand_id else None
        brand_prompt, brand_logo = format_brand_kit_prompt(resolved_brand_id) if brand_kit else ("", None)

        source_html = str(source_design.get("html") or (source_design.get("page_htmls") or [""])[0] or "")
        source_dna = source_design.get("series_dna") or source_design.get("style_dna")
        dna_ref = _build_repurpose_dna_context(source_design, source_html, source_dna)
        copy_context = _build_repurpose_copy_context(source_design, source_html, source_instruction)

        media_assets = _collect_repurpose_media_assets(source_task, source_design)
        repurpose_id = f"task_{uuid.uuid4().hex[:12]}"
        fmt_desc = ", ".join(fmt for fmt, _, _ in parsed_targets)
        await create_task(
            task_id=repurpose_id,
            preset_id="repurpose_design",
            instruction=f"多端裂变 [{source_task_id}] -> {fmt_desc}",
            files=list(media_assets.values()),
            status="running",
            brand_kit_id=resolved_brand_id,
        )

        variants: list[dict[str, Any]] = []
        variant_pngs: list[Path] = []
        variant_htmls: list[str] = []
        critic_notes: list[str] = []

        try:
            for fmt_label, width, height in parsed_targets:
                canvas = {"width": width, "height": height, "scale": 2}
                layout_hint = _layout_guidance_for_ratio(width, height)
                repurpose_prompt = (
                    f"【多端尺寸裂变重构任务（目标画幅 {width}×{height} · {fmt_label}）】\n"
                    f"{layout_hint}\n\n"
                    f"【必须锁定的原作品核心文案与品牌内容】\n{copy_context}\n\n"
                    "硬性约束：严禁更改原主题文案与品牌配色风格，保持字体调性与视觉 DNA 统一，按新画幅比例重新布局确保文字清晰无溢出。"
                )

                html_code = await generate_freeform_html(
                    system_prompt=brand_prompt,
                    user_prompt=repurpose_prompt,
                    canvas=canvas,
                    style_dna=dna_ref,
                    brand_prompt=brand_prompt,
                    media_assets=media_assets,
                )
                html_code = resolve_media_assets_in_html(html_code, media_assets)
                html_code = _fallback_embed_media_html(html_code, media_assets)
                html_code = _enforce_brand_html(html_code, brand_kit, brand_logo)

                safe_fmt = re.sub(r"[^a-zA-Z0-9_-]", "_", fmt_label).strip("_") or "fmt"
                out_png = (settings.outputs_dir / f"{repurpose_id}_v1_{safe_fmt}_{width}x{height}.png").resolve()
                await render_raw_html_to_png(
                    html_code=html_code,
                    canvas=canvas,
                    output_path=out_png,
                    media_assets=media_assets,
                )

                fmt_critic: list[str] = []
                for round_idx in range(1):
                    try:
                        inspection = await inspect_freeform_design(
                            out_png,
                            f"{fmt_label} ({width}x{height}) 尺寸裂变：{source_instruction[:80]}",
                        )
                    except Exception as exc:
                        fmt_critic.append(f"[{fmt_label}] VLM 质检跳过（{exc}）")
                        break
                    fb = str(inspection.get("feedback", "")).strip()
                    if fb:
                        fmt_critic.append(f"[{fmt_label}] {fb}")
                    fix = str(inspection.get("fix_instructions") or "").strip()
                    if inspection.get("passed", True) or not fix:
                        break
                    html_code = await generate_freeform_html(
                        system_prompt=brand_prompt,
                        user_prompt=repurpose_prompt,
                        canvas=canvas,
                        style_dna=dna_ref,
                        current_html=html_code,
                        fix_instructions=fix,
                        brand_prompt=brand_prompt,
                        media_assets=media_assets,
                    )
                    html_code = resolve_media_assets_in_html(html_code, media_assets)
                    html_code = _fallback_embed_media_html(html_code, media_assets)
                    html_code = _enforce_brand_html(html_code, brand_kit, brand_logo)
                    await render_raw_html_to_png(
                        html_code=html_code,
                        canvas=canvas,
                        output_path=out_png,
                        media_assets=media_assets,
                    )

                critic_notes.extend(fmt_critic or [f"[{fmt_label}] 质检通过"])
                variant_pngs.append(out_png)
                variant_htmls.append(html_code)
                variants.append(
                    {
                        "format": fmt_label,
                        "width": width,
                        "height": height,
                        "png_path": str(out_png),
                        "critic_report": " | ".join(fmt_critic) if fmt_critic else "通过",
                    }
                )

            zip_path = (settings.outputs_dir / f"{repurpose_id}_v1.zip").resolve()
            export_images_to_zip(variant_pngs, zip_path)

            output_files = {
                "pngs": [str(p) for p in variant_pngs],
                "zip": str(zip_path),
            }
            saved_design: dict[str, Any] = {
                "render_mode": "repurpose",
                "source_task_id": source_task_id,
                "series_dna": source_dna if isinstance(source_dna, (dict, str)) else {},
                "variants": variants,
                "page_htmls": variant_htmls,
                "media_assets": media_assets,
                "output_files": output_files,
            }
            if brand_kit:
                saved_design["brand_kit_id"] = str(brand_kit.get("id") or "")
                saved_design["brand_colors"] = dict(brand_kit.get("colors") or {})

            critic_report = "\n".join(critic_notes)
            await update_task(
                repurpose_id,
                status="done",
                version=1,
                design_json=saved_design,
                output_file=str(zip_path),
                critic_report=critic_report,
                error=None,
            )
            await append_history(
                repurpose_id,
                {
                    "role": "assistant",
                    "type": "render_done",
                    "engine": "repurpose",
                    "version": 1,
                    "source_task_id": source_task_id,
                    "output_file": str(zip_path),
                    "output_files": output_files,
                    "critic_report": critic_report,
                },
            )
            return {
                "ok": True,
                "task_id": repurpose_id,
                "source_task_id": source_task_id,
                "status": "done",
                "version": 1,
                "output_file": str(zip_path),
                "zip_path": str(zip_path),
                "variants": variants,
                "critic_report": critic_report,
            }
        except Exception as exc:
            await update_task(
                repurpose_id,
                status="failed",
                error=f"{exc}\n{traceback.format_exc()}",
            )
            raise

    async def _execute_batch_data_track(
        self,
        task: dict[str, Any],
        preset: dict[str, Any],
        effective_instruction: str,
        active_files: list[str],
        current_design: dict[str, Any] | None,
        is_revision: bool,
        brand_kit: dict[str, Any] | None = None,
        brand_prompt: str = "",
        brand_logo: str | None = None,
    ) -> None:
        """Execute batch CSV/Excel poster generation locked to one series_dna & master HTML."""
        task_id = task["task_id"]
        table_path: Path | None = None
        for raw_file in active_files:
            candidate = _resolve_local_file(raw_file)
            if candidate is not None and is_tabular_file(candidate):
                table_path = candidate
                break

        if table_path is None:
            question = "表格批量生图必须通过 --files / files 传入本地 .csv 或 .xlsx 表格文件路径（支持包含 title、subtitle、price、highlight、image_path 列，单次上限 30 行）。"
            await update_task(
                task_id,
                status="need_input",
                clarify_question=question,
            )
            await append_history(
                task_id,
                {"role": "assistant", "type": "clarify", "content": question},
            )
            return

        parsed_table = parse_tabular_file(table_path, max_rows=30)
        columns: list[str] = parsed_table["columns"]
        rows: list[dict[str, str]] = parsed_table["rows"]
        image_col = _detect_table_image_column(columns)
        text_columns = [c for c in columns if c != image_col] or list(columns)
        has_row_image = bool(
            image_col and any(str(r.get(image_col) or "").strip() for r in rows)
        )

        canvas = _infer_dynamic_canvas(
            preset=preset,
            instruction=effective_instruction,
            current_design=current_design,
        )
        next_version = int(task.get("version") or 0) + 1
        system_prompt = str(preset.get("system_prompt") or "")

        master_bundle = await generate_batch_master_template(
            system_prompt=system_prompt,
            user_prompt=effective_instruction,
            canvas=canvas,
            text_columns=text_columns,
            sample_row=rows[0],
            has_row_image=has_row_image,
            brand_prompt=brand_prompt,
        )
        series_dna = master_bundle.get("series_dna") or {}
        if brand_kit:
            series_dna = apply_brand_to_series_dna(series_dna, brand_kit)
        master_html = _ensure_batch_placeholders(
            master_html=str(master_bundle.get("master_html") or ""),
            text_columns=text_columns,
            sample_row=rows[0],
            has_row_image=has_row_image,
        )

        batch_dir = (settings.outputs_dir / f"{task_id}_v{next_version}_batch").resolve()
        batch_dir.mkdir(parents=True, exist_ok=True)
        total_rows = len(rows)

        # Render row 1 first and run 1 VLM check so any layout flaw in master_html is fixed for all rows
        row1_img_uri = _resolve_row_image_uri(rows[0].get(image_col, "") if image_col else "", table_path)
        row1_html = _render_batch_row_html(
            master_html=master_html,
            row_data=rows[0],
            text_columns=text_columns,
            row_index=1,
            total_rows=total_rows,
            row_image_uri=row1_img_uri,
            brand_kit=brand_kit,
            brand_logo=brand_logo,
        )
        probe_png = batch_dir / "_row1_probe.png"
        await render_raw_html_to_png(html_code=row1_html, canvas=canvas, output_path=probe_png)
        critic_notes: list[str] = []
        try:
            inspection = await inspect_freeform_design(
                probe_png,
                f"批量表格生图母版第 1/{total_rows} 行质检（保持占位符排版留白）：{effective_instruction[:80]}",
            )
            fb = str(inspection.get("feedback", "")).strip()
            if fb:
                critic_notes.append(f"[母版第1行质检] {fb}")
            fix = str(inspection.get("fix_instructions") or "").strip()
            if not inspection.get("passed", True) and fix:
                repaired = await generate_freeform_html(
                    system_prompt=system_prompt,
                    user_prompt=(
                        f"{effective_instruction}\n保留所有字段占位符："
                        + ", ".join(f"{{{{{c}}}}}" for c in text_columns)
                        + (" 与 {{ROW_IMAGE}}" if has_row_image else "")
                    ),
                    canvas=canvas,
                    style_dna=json.dumps(series_dna, ensure_ascii=False),
                    current_html=master_html,
                    fix_instructions=fix + "（严禁替换掉 {{列名}} 占位符与 {{ROW_IMAGE}}）",
                    brand_prompt=brand_prompt,
                )
                candidate_html = _ensure_batch_placeholders(
                    master_html=repaired,
                    text_columns=text_columns,
                    sample_row=rows[0],
                    has_row_image=has_row_image,
                )
                if all(f"{{{{{c}}}}}" in candidate_html for c in text_columns[:2]):
                    master_html = candidate_html
        except Exception as exc:
            critic_notes.append(f"[母版第1行质检跳过] {exc}")
        finally:
            probe_png.unlink(missing_ok=True)

        row_png_paths: list[Path] = []
        page_htmls: list[str] = []
        manifest_items: list[dict[str, Any]] = []

        for idx, row_data in enumerate(rows, start=1):
            row_img_uri = _resolve_row_image_uri(
                row_data.get(image_col, "") if image_col else "",
                table_path,
            )
            row_html = _render_batch_row_html(
                master_html=master_html,
                row_data=row_data,
                text_columns=text_columns,
                row_index=idx,
                total_rows=total_rows,
                row_image_uri=row_img_uri,
                brand_kit=brand_kit,
                brand_logo=brand_logo,
            )
            first_label = str(row_data.get(text_columns[0], "") or f"row_{idx}").strip()
            safe_slug = re.sub(r'[\\/:*?"<>|\s]+', "_", first_label).strip("_")[:18] or f"item_{idx}"
            out_name = f"{idx:03d}_{safe_slug}.png"
            row_png = (batch_dir / out_name).resolve()
            await render_raw_html_to_png(html_code=row_html, canvas=canvas, output_path=row_png)
            row_png_paths.append(row_png)
            page_htmls.append(row_html)
            manifest_items.append(
                {
                    "row_index": idx,
                    "filename": out_name,
                    "png_path": str(row_png),
                    "width": int(canvas.get("width", 900)) * int(canvas.get("scale", 2)),
                    "height": int(canvas.get("height", 1200)) * int(canvas.get("scale", 2)),
                    "image_resolved": bool(row_img_uri),
                    "data": row_data,
                }
            )

        manifest_data = {
            "task_id": task_id,
            "version": next_version,
            "source_file": str(table_path),
            "total_rows": parsed_table["total_rows"],
            "rendered_rows": len(row_png_paths),
            "truncated": parsed_table["truncated"],
            "columns": columns,
            "series_dna": series_dna,
            "items": manifest_items,
        }
        manifest_path = (batch_dir / "manifest.json").resolve()
        manifest_path.write_text(json.dumps(manifest_data, ensure_ascii=False, indent=2), encoding="utf-8")

        zip_path = (settings.outputs_dir / f"{task_id}_v{next_version}.zip").resolve()
        export_images_to_zip([*row_png_paths, manifest_path], zip_path)

        output_files = {
            "pngs": [str(p) for p in row_png_paths],
            "manifest": str(manifest_path),
            "zip": str(zip_path),
        }
        saved_design: dict[str, Any] = {
            "render_mode": "batch_freeform",
            "canvas": canvas,
            "series_dna": series_dna,
            "master_html": master_html,
            "page_htmls": page_htmls,
            "manifest": manifest_data,
            "output_files": output_files,
        }
        if brand_kit:
            saved_design["brand_kit_id"] = str(brand_kit.get("id") or "")
            saved_design["brand_colors"] = dict(brand_kit.get("colors") or {})

        summary_note = (
            f"批量数据生图完成（共生成 {len(row_png_paths)} 张 PNG"
            + ("，超出 30 行已自动截断" if parsed_table["truncated"] else "")
            + "，含 manifest.json）"
        )
        critic_report = "\n".join([*critic_notes, summary_note])

        await update_task(
            task_id,
            status="done",
            version=next_version,
            design_json=saved_design,
            output_file=str(zip_path),
            critic_report=critic_report,
            clarify_question=None,
            error=None,
        )
        await append_history(
            task_id,
            {
                "role": "assistant",
                "type": "render_done",
                "engine": "batch_data",
                "version": next_version,
                "output_file": str(zip_path),
                "output_files": output_files,
                "rendered_rows": len(row_png_paths),
                "critic_report": critic_report,
            },
        )


REPURPOSE_FORMAT_MAP: dict[str, tuple[int, int]] = {
    "xhs_3_4": (900, 1200),
    "wechat_16_9": (1280, 720),
    "moments_1_1": (1080, 1080),
    "douyin_9_16": (1080, 1920),
}

_TABLE_IMAGE_COLUMNS = {"image_path", "image", "img", "photo", "pic", "图片", "图片路径", "商品图"}


def _parse_repurpose_formats(raw_formats: list[str]) -> list[tuple[str, int, int]]:
    """Parse preset names or WxH specs into validated (label, width, height) tuples."""
    if not raw_formats:
        raise ValueError("target_formats 不能为空，请至少指定 1 个目标规格（如 wechat_16_9、moments_1_1 或 1200x1600）。")
    parsed: list[tuple[str, int, int]] = []
    seen: set[str] = set()
    for raw in raw_formats:
        item = str(raw or "").strip()
        if not item:
            continue
        key = item.lower()
        if key in REPURPOSE_FORMAT_MAP:
            w, h = REPURPOSE_FORMAT_MAP[key]
            label = key
        else:
            m = re.match(r"^(\d{3,4})\s*[xX×*]\s*(\d{3,4})$", item)
            if not m:
                raise ValueError(
                    f"不支持的目标尺寸 '{item}'；支持 xhs_3_4 / wechat_16_9 / moments_1_1 / douyin_9_16 或 WxH（如 1200x1600）。"
                )
            w = max(320, min(2560, int(m.group(1))))
            h = max(320, min(2560, int(m.group(2))))
            label = f"{w}x{h}"
        if label not in seen:
            seen.add(label)
            parsed.append((label, w, h))
    if not parsed:
        raise ValueError("未解析出有效的目标裂变规格。")
    return parsed


def _layout_guidance_for_ratio(width: int, height: int) -> str:
    """Return aspect-ratio-specific composition restructuring guidance."""
    ratio = width / max(1, height)
    if ratio >= 1.3:
        return (
            "【横版宽屏构图（左右分栏）】请重构为左右双区非对称横版构图：左侧放置主标题、副标题、关键卖点与底部署名；"
            "右侧呈现摄影主视觉或核心 SVG/图表图形，严格禁止纵向堆积导致底部裁切。"
        )
    if 0.85 <= ratio <= 1.18:
        return (
            "【方形画幅构图（居中紧凑）】请重构为 1:1 均衡模块化构图：主标题、核心视觉主图/图形与要点信息在正方形画布内"
            "居中或 2×2 紧凑分布，四周保持 ≥52px 呼吸感留白。"
        )
    return (
        "【竖版长屏构图（上下视觉流）】请重构为自上而下三段式竖版阅读流：顶部眉标与大字主标题、中部主视觉/配图、底部要点与署名，"
        "确保四周安全留白 ≥56px。"
    )


def _build_repurpose_dna_context(
    source_design: dict[str, Any],
    source_html: str,
    source_dna: Any,
) -> str:
    """Build compact visual DNA reference string from series_dna, theme, or source HTML styles."""
    if isinstance(source_dna, dict) and source_dna:
        return json.dumps(source_dna, ensure_ascii=False, indent=2)
    if isinstance(source_dna, str) and source_dna.strip():
        return source_dna.strip()
    if isinstance(source_design.get("theme"), dict) and source_design["theme"]:
        return "原作品配色主题：\n" + json.dumps(source_design["theme"], ensure_ascii=False, indent=2)
    style_match = re.search(r"<style[^>]*>([\s\S]*?)</style>", source_html or "", flags=re.IGNORECASE)
    if style_match:
        return "原作品 CSS 视觉规范摘录（请严格延续同款色板与字体调性）：\n" + style_match.group(1)[:1500]
    return "保持原作品统一商业质感、色彩体系与字体层级。"


def _build_repurpose_copy_context(
    source_design: dict[str, Any],
    source_html: str,
    source_instruction: str,
) -> str:
    """Extract canonical copy strings from HTML/JSON so repurposed variants never drop copy."""
    lines = [f"原始需求：{source_instruction}"]
    for key in ("title", "subtitle", "eyebrow", "footer_tag", "summary_quote", "cta"):
        val = source_design.get(key)
        if isinstance(val, str) and val.strip():
            lines.append(f"{key}: {val.strip()}")
    if source_html:
        body_match = re.search(r"<body[^>]*>([\s\S]*?)</body>", source_html, flags=re.IGNORECASE)
        body_fragment = body_match.group(1) if body_match else source_html
        body_no_svg = re.sub(r"<svg[\s\S]*?</svg>", " ", body_fragment, flags=re.IGNORECASE)
        body_no_script = re.sub(r"<script[\s\S]*?</script>", " ", body_no_svg, flags=re.IGNORECASE)
        plain = re.sub(r"<[^>]+>", " ", body_no_script)
        plain = re.sub(r"\s+", " ", plain).strip()
        if plain:
            lines.append(f"原页面已有可见文案摘录：{plain[:650]}")
    return "\n".join(lines)


def _collect_repurpose_media_assets(
    source_task: dict[str, Any],
    source_design: dict[str, Any],
) -> dict[str, str]:
    """Collect existing local media URIs and user files from the source task."""
    assets = _filter_existing_media_assets(source_design.get("media_assets"))
    page_media = source_design.get("page_media_assets")
    if not assets and isinstance(page_media, list):
        for item in page_media:
            assets.update(_filter_existing_media_assets(item))
            if assets:
                break
    if not assets:
        files = _collect_latest_files(source_task, None)
        for idx, fp in enumerate(_extract_image_attachments(files)[:2]):
            assets[f"source_photo_{idx}"] = Path(fp).resolve().as_uri()
    return assets


def _detect_table_image_column(columns: list[str]) -> str:
    for col in columns:
        if col.strip().lower() in _TABLE_IMAGE_COLUMNS or col.strip() in _TABLE_IMAGE_COLUMNS:
            return col
    return ""


def _resolve_row_image_uri(raw_val: str, table_path: Path) -> str:
    cleaned = (raw_val or "").strip()
    if not cleaned:
        return ""
    for candidate in (
        Path(cleaned),
        table_path.parent / cleaned,
        settings.base_dir / cleaned,
    ):
        try:
            resolved = candidate.resolve()
            if resolved.exists() and resolved.is_file():
                return resolved.as_uri()
        except OSError:
            continue
    return ""


def _ensure_batch_placeholders(
    master_html: str,
    text_columns: list[str],
    sample_row: dict[str, str],
    has_row_image: bool,
) -> str:
    """Restore any sample row text mistakenly hardcoded instead of {{col}} tokens."""
    html = master_html
    for col in text_columns:
        token = f"{{{{{col}}}}}"
        if token in html:
            continue
        col_alt = f"{{{{COL_{col}}}}}"
        if col_alt in html:
            html = html.replace(col_alt, token)
            continue
        sample_val = str(sample_row.get(col) or "").strip()
        if len(sample_val) >= 2:
            # Replace inside body only to avoid touching <style> declarations
            body_idx = html.lower().find("<body")
            if body_idx != -1:
                head_part, body_part = html[:body_idx], html[body_idx:]
                if sample_val in body_part:
                    body_part = body_part.replace(sample_val, token, 1)
                    html = head_part + body_part

    missing_cols = [c for c in text_columns if f"{{{{{c}}}}}" not in html]
    if missing_cols:
        extra_tags = "".join(
            f'<div style="font-size:20px;line-height:1.4;margin-top:6px;">{{{{{c}}}}}</div>'
            for c in missing_cols
        )
        block = f'<div class="batch-extra-fields" style="padding:12px 48px;">{extra_tags}</div>'
        body_close = html.lower().rfind("</body>")
        if body_close != -1:
            html = html[:body_close] + block + "\n" + html[body_close:]
        else:
            html = html + block

    if has_row_image and "{{ROW_IMAGE}}" not in html:
        img_block = (
            '<div class="batch-row-photo" style="margin:12px auto;width:78%;height:320px;border-radius:12px;overflow:hidden;">'
            '<img src="{{ROW_IMAGE}}" alt="配图" style="width:100%;height:100%;object-fit:cover;display:block;" /></div>'
        )
        body_close = html.lower().rfind("</body>")
        if body_close != -1:
            html = html[:body_close] + img_block + "\n" + html[body_close:]
        else:
            html = html + img_block
    return html


def _render_batch_row_html(
    master_html: str,
    row_data: dict[str, str],
    text_columns: list[str],
    row_index: int,
    total_rows: int,
    row_image_uri: str,
    brand_kit: dict[str, Any] | None,
    brand_logo: str | None,
) -> str:
    """Substitute one row's fields and local image into the locked master HTML template."""
    html = master_html
    html = re.sub(r"\{\{\s*ROW_NO\s*\}\}", f"{row_index:02d} / {total_rows:02d}", html)
    for col in text_columns:
        escaped_val = html_escape(str(row_data.get(col) or ""))
        for pat in (
            r"\{\{\s*" + re.escape(col) + r"\s*\}\}",
            r"\{\{\s*COL_" + re.escape(col) + r"\s*\}\}",
        ):
            html = re.sub(pat, lambda _m, v=escaped_val: v, html)

    if row_image_uri:
        html = re.sub(r"\{\{\s*ROW_IMAGE\s*\}\}", lambda _m, u=row_image_uri: u, html)
    else:
        html = re.sub(
            r"<img\b[^>]*\{\{\s*ROW_IMAGE\s*\}\}[^>]*/?>",
            "",
            html,
            flags=re.IGNORECASE,
        )
    return _enforce_brand_html(html, brand_kit, brand_logo)
