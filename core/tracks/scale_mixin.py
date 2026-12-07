"""Scale tracks: multi-format repurposing and CSV/Excel batch poster generation."""

from __future__ import annotations

import json
import re
import traceback
import uuid
from html import escape as html_escape
from pathlib import Path
from typing import Any

from core.config import settings
from core.database import append_history, create_task, get_task, update_task
from core.doc_parser import is_tabular_file, parse_tabular_file
from core.tracks.media_mixin import (
    collect_latest_files,
    enforce_brand_html,
    extract_image_attachments,
    filter_existing_media_assets,
    infer_dynamic_canvas,
    resolve_local_file,
)
from providers.llm_provider import generate_batch_master_template, generate_freeform_html
from providers.prompts.scale_prompts import build_repurpose_prompt
from renderers.export_renderer import export_images_to_zip
from renderers.html_renderer import render_raw_html_to_png

REPURPOSE_FORMAT_MAP: dict[str, tuple[int, int]] = {
    "xhs_3_4": (900, 1200),
    "wechat_16_9": (1280, 720),
    "moments_1_1": (1080, 1080),
    "douyin_9_16": (1080, 1920),
}

_TABLE_IMAGE_COLUMNS = {"image_path", "image", "img", "photo", "pic", "图片", "图片路径", "商品图"}


def _parse_repurpose_formats(raw_formats: list[str]) -> list[tuple[str, int, int]]:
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


def _build_repurpose_dna_context(source_design: dict[str, Any], source_html: str, source_dna: Any) -> str:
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
        plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body_no_script)).strip()
        if plain:
            lines.append(f"原页面已有可见文案摘录：{plain[:650]}")
    return "\n".join(lines)


def _collect_repurpose_media_assets(
    source_task: dict[str, Any],
    source_design: dict[str, Any],
) -> dict[str, str]:
    assets = filter_existing_media_assets(source_design.get("media_assets"))
    page_media = source_design.get("page_media_assets")
    if not assets and isinstance(page_media, list):
        for item in page_media:
            assets.update(filter_existing_media_assets(item))
            if assets:
                break
    if not assets:
        files = collect_latest_files(source_task, None)
        for idx, fp in enumerate(extract_image_attachments(files)[:2]):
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
    for candidate in (Path(cleaned), table_path.parent / cleaned, settings.base_dir / cleaned):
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
            body_idx = html.lower().find("<body")
            if body_idx != -1:
                head_part, body_part = html[:body_idx], html[body_idx:]
                if sample_val in body_part:
                    html = head_part + body_part.replace(sample_val, token, 1)

    missing_cols = [c for c in text_columns if f"{{{{{c}}}}}" not in html]
    if missing_cols:
        extra_tags = "".join(
            f'<div style="font-size:20px;line-height:1.4;margin-top:6px;">{{{{{c}}}}}</div>'
            for c in missing_cols
        )
        block = f'<div class="batch-extra-fields" style="padding:12px 48px;">{extra_tags}</div>'
        body_close = html.lower().rfind("</body>")
        html = html[:body_close] + block + "\n" + html[body_close:] if body_close != -1 else html + block

    if has_row_image and "{{ROW_IMAGE}}" not in html:
        img_block = (
            '<div class="batch-row-photo" style="margin:12px auto;width:78%;height:320px;border-radius:12px;overflow:hidden;">'
            '<img src="{{ROW_IMAGE}}" alt="配图" style="width:100%;height:100%;object-fit:cover;display:block;" /></div>'
        )
        body_close = html.lower().rfind("</body>")
        html = html[:body_close] + img_block + "\n" + html[body_close:] if body_close != -1 else html + img_block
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
    html = re.sub(r"\{\{\s*ROW_NO\s*\}\}", f"{row_index:02d} / {total_rows:02d}", master_html)
    for col in text_columns:
        escaped_val = html_escape(str(row_data.get(col) or ""))
        for pat in (r"\{\{\s*" + re.escape(col) + r"\s*\}\}", r"\{\{\s*COL_" + re.escape(col) + r"\s*\}\}"):
            html = re.sub(pat, lambda _m, v=escaped_val: v, html)

    if row_image_uri:
        html = re.sub(r"\{\{\s*ROW_IMAGE\s*\}\}", lambda _m, u=row_image_uri: u, html)
    else:
        html = re.sub(r"<img\b[^>]*\{\{\s*ROW_IMAGE\s*\}\}[^>]*/?>", "", html, flags=re.IGNORECASE)
    return enforce_brand_html(html, brand_kit, brand_logo)


class ScaleMixin:
    """Mixin implementing multi-format repurposing and CSV/Excel batch poster production."""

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

        resolved_brand_id, brand_kit, brand_prompt, brand_logo = self._resolve_brand("", source_task, source_design)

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
                repurpose_prompt = build_repurpose_prompt(
                    fmt_label=fmt_label,
                    width=width,
                    height=height,
                    layout_hint=_layout_guidance_for_ratio(width, height),
                    copy_context=copy_context,
                )

                html_code = await generate_freeform_html(
                    system_prompt=brand_prompt,
                    user_prompt=repurpose_prompt,
                    canvas=canvas,
                    style_dna=dna_ref,
                    brand_prompt=brand_prompt,
                    media_assets=media_assets,
                )
                html_code = self._finalize_freeform_html(html_code, brand_kit, brand_logo, media_assets)

                safe_fmt = re.sub(r"[^a-zA-Z0-9_-]", "_", fmt_label).strip("_") or "fmt"
                out_png = (settings.outputs_dir / f"{repurpose_id}_v1_{safe_fmt}_{width}x{height}.png").resolve()
                await render_raw_html_to_png(
                    html_code=html_code,
                    canvas=canvas,
                    output_path=out_png,
                    media_assets=media_assets,
                )

                fmt_critic: list[str] = []
                for _round_idx in range(1):
                    try:
                        inspection = await self._inspect_freeform(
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
                    html_code = self._finalize_freeform_html(html_code, brand_kit, brand_logo, media_assets)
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

            output_files = {"pngs": [str(p) for p in variant_pngs], "zip": str(zip_path)}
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
            await update_task(repurpose_id, status="failed", error=f"{exc}\n{traceback.format_exc()}")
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
            candidate = resolve_local_file(raw_file)
            if candidate is not None and is_tabular_file(candidate):
                table_path = candidate
                break

        if table_path is None:
            question = "表格批量生图必须通过 --files / files 传入本地 .csv 或 .xlsx 表格文件路径（支持包含 title、subtitle、price、highlight、image_path 列，单次上限 30 行）。"
            await update_task(task_id, status="need_input", clarify_question=question)
            await append_history(task_id, {"role": "assistant", "type": "clarify", "content": question})
            return

        parsed_table = parse_tabular_file(table_path, max_rows=30)
        columns: list[str] = parsed_table["columns"]
        rows: list[dict[str, str]] = parsed_table["rows"]
        image_col = _detect_table_image_column(columns)
        text_columns = [c for c in columns if c != image_col] or list(columns)
        has_row_image = bool(image_col and any(str(r.get(image_col) or "").strip() for r in rows))

        canvas = infer_dynamic_canvas(preset=preset, instruction=effective_instruction, current_design=current_design)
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
        series_dna = self._apply_brand_to_series_dna(master_bundle.get("series_dna") or {}, brand_kit)
        master_html = _ensure_batch_placeholders(
            master_html=str(master_bundle.get("master_html") or ""),
            text_columns=text_columns,
            sample_row=rows[0],
            has_row_image=has_row_image,
        )

        batch_dir = (settings.outputs_dir / f"{task_id}_v{next_version}_batch").resolve()
        batch_dir.mkdir(parents=True, exist_ok=True)
        total_rows = len(rows)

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
            inspection = await self._inspect_freeform(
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
            row_img_uri = _resolve_row_image_uri(row_data.get(image_col, "") if image_col else "", table_path)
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

        output_files = {"pngs": [str(p) for p in row_png_paths], "manifest": str(manifest_path), "zip": str(zip_path)}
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
