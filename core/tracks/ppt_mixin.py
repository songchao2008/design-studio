"""Multi-page routing, template PPTX export, and 16:9 hybrid freeform PPT execution track."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.config import settings
from core.database import append_history, update_task
from core.doc_parser import extract_text_from_file, is_document_file
from core.tracks.media_mixin import (
    detect_target_page_indices,
    extract_image_attachments,
    filter_existing_media_assets,
    prepare_media_assets,
    resolve_local_file,
)
from providers.llm_provider import (
    deep_merge,
    generate_design_json,
    generate_freeform_page_html,
    generate_freeform_series_plan,
)
from renderers.export_renderer import export_images_to_pdf, export_images_to_zip, export_slides_to_pptx
from renderers.html_renderer import render_hybrid_ppt_slide, render_raw_html_to_png


def resolve_template_name_from_preset(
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


class PPTMixin:
    """Mixin implementing multi-page routing, legacy template PPT export, and hybrid_freeform PPT."""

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
        """Execute multi-page suite generation (template, freeform, or hybrid_freeform render_mode)."""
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
            candidate = resolve_local_file(raw_file)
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

        clean_current_design = (
            {k: v for k, v in current_design.items() if k != "output_files"}
            if isinstance(current_design, dict)
            else None
        )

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

            resolved_template = resolve_template_name_from_preset(preset, render_design)
            page_png = (settings.outputs_dir / f"{task_id}_v{next_version}_p{idx}.png").resolve()
            await self.renderer.render_to_png(
                preset=preset,
                design_json=render_design,
                output_path=page_png,
                template_override=resolved_template,
            )

            if idx == 1:
                inspection = await self._inspect_template(page_png, render_design)
                feedback = str(inspection.get("feedback", "")).strip()
                if feedback:
                    critic_notes.append(f"[首页质检] {feedback}")
                patch = inspection.get("patch") or {}
                if not inspection.get("passed", True) and isinstance(patch, dict) and patch:
                    render_design = deep_merge(render_design, patch)
                    for patched_key in patch:
                        if patched_key != "theme":
                            page_dict[patched_key] = render_design[patched_key]
                    resolved_template = resolve_template_name_from_preset(preset, render_design)
                    await self.renderer.render_to_png(
                        preset=preset,
                        design_json=render_design,
                        output_path=page_png,
                        template_override=resolved_template,
                    )

            normalized_pages.append(page_dict)
            page_pngs.append(page_png)

        output_files: dict[str, Any] = {"pngs": [str(p) for p in page_pngs]}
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
        """Hybrid freeform deck: industry-adaptive HTML/SVG/ECharts visuals + 1:1 native editable text layer."""
        task_id = task["task_id"]
        canvas = {
            "width": 1280,
            "height": 720,
            "scale": int((preset.get("canvas") or {}).get("scale", 2) or 2),
        }
        next_version = int(task.get("version") or 0) + 1

        doc_snippets: list[str] = []
        for raw_file in active_files:
            candidate = resolve_local_file(raw_file)
            if candidate is not None and is_document_file(candidate):
                extracted = extract_text_from_file(candidate, max_chars=12000)
                if extracted:
                    doc_snippets.append(f"【文档：{candidate.name}】\n{extracted}")
        image_attachments = extract_image_attachments(active_files)

        llm_instruction = (
            f"{effective_instruction}\n\n以下是用户附带的参考文档内容：\n\n" + "\n\n".join(doc_snippets)
            if doc_snippets
            else effective_instruction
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
            target_indices = detect_target_page_indices(effective_instruction, len(prev_pages))
            if target_indices:
                is_targeted_page_revision = True

        if is_targeted_page_revision:
            series_dna = prev_design.get("series_dna") or {}
            pages = [dict(p) for p in prev_pages]
        else:
            prev_plan = (
                {"series_dna": prev_design.get("series_dna") or {}, "pages": prev_pages}
                if (is_revision and prev_pages)
                else None
            )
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

        series_dna = self._apply_brand_to_series_dna(series_dna, brand_kit)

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
            saved_page_media = filter_existing_media_assets(prev_media_list[idx] if idx < len(prev_media_list) else {})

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
                page_media = await prepare_media_assets(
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
            print(f"[hybrid_ppt] Generating P{page_no}/{total_pages} ({page_spec.get('layout_archetype', '')})...", flush=True)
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
            html_code = self._finalize_freeform_html(html_code, brand_kit, brand_logo, page_media)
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
                    inspection = await self._inspect_freeform(preview_png, vlm_topic)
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
                html_code = self._finalize_freeform_html(html_code, brand_kit, brand_logo, page_media)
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
            slides_assets=[{"bg_png_path": page_bgs[i], "text_blocks": page_text_blocks[i]} for i in range(total_pages)],
            output_path=pptx_path,
            canvas_w=canvas["width"],
            canvas_h=canvas["height"],
        )

        output_files = {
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
