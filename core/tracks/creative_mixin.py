"""Single-page freeform/style_clone & multi-page freeform carousel execution tracks."""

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
    infer_dynamic_canvas,
    prepare_media_assets,
    resolve_local_file,
)
from providers.llm_provider import (
    generate_freeform_html,
    generate_freeform_page_html,
    generate_freeform_series_plan,
    plan_freeform_media,
)
from renderers.export_renderer import export_images_to_pdf, export_images_to_zip
from renderers.html_renderer import render_raw_html_to_png


class CreativeMixin:
    """Mixin implementing freeform, style_clone, and freeform multi-page suite tracks."""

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
            ref_path = resolve_local_file(active_files[0] if active_files else None)
            if not style_dna and ref_path is None:
                question = "请先提供需要复刻风格的参考图本地路径（通过 --files / files 传入），再由我提取视觉 DNA 并套用您的新文案。"
                await update_task(task_id, status="need_input", clarify_question=question)
                await append_history(task_id, {"role": "assistant", "type": "clarify", "content": question})
                return

            if not style_dna or (is_revision and ref_path is not None and active_files):
                assert ref_path is not None
                style_dna = await self._extract_style_dna(ref_path)

            content_attachments = active_files[1:] if len(active_files) > 1 else []

        canvas = infer_dynamic_canvas(
            preset=preset,
            instruction=effective_instruction,
            current_design=current_design,
            reference_image_path=ref_path,
        )

        next_version = int(task.get("version") or 0) + 1
        user_image_files = extract_image_attachments(content_attachments)
        saved_slots = list((current_design or {}).get("image_slots") or [])
        saved_media = filter_existing_media_assets((current_design or {}).get("media_assets"))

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
            media_assets = await prepare_media_assets(
                task_id=task_id,
                version=next_version,
                slots=image_slots,
                user_image_files=user_image_files,
                canvas=canvas,
                instruction=effective_instruction,
            )
        else:
            image_slots = saved_slots
            media_assets = await prepare_media_assets(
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
        html_code = self._finalize_freeform_html(html_code, brand_kit, brand_logo, media_assets)

        await render_raw_html_to_png(
            html_code=html_code,
            canvas=canvas,
            output_path=output_path,
            attached_files=content_attachments,
            media_assets=media_assets,
        )

        critic_feedback_notes: list[str] = []
        for round_idx in range(2):
            inspection = await self._inspect_freeform(output_path, effective_instruction)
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
            html_code = self._finalize_freeform_html(html_code, brand_kit, brand_logo, media_assets)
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
        prev_pngs = ((prev_design.get("output_files") or {}).get("pngs") or []) if isinstance(prev_design, dict) else []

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

        series_dna = self._apply_brand_to_series_dna(series_dna, brand_kit)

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
            saved_page_media = filter_existing_media_assets(prev_media_list[idx] if idx < len(prev_media_list) else {})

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
            html_code = self._finalize_freeform_html(html_code, brand_kit, brand_logo, page_media)
            await render_raw_html_to_png(
                html_code=html_code,
                canvas=canvas,
                output_path=page_png,
                attached_files=image_attachments,
                media_assets=page_media,
            )

            vlm_topic = (
                f"第 {page_no}/{total_pages} 页《{page_spec.get('title', '')}》"
                f"（版式：{page_spec.get('layout_archetype', '')}，需保持全套视觉规范一致且文字零溢出重叠）"
            )
            for round_idx in range(1):
                print(f"[freeform_multi_page] VLM inspecting P{page_no} (round {round_idx + 1})...", flush=True)
                try:
                    inspection = await self._inspect_freeform(page_png, vlm_topic)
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
                html_code = self._finalize_freeform_html(html_code, brand_kit, brand_logo, page_media)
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
