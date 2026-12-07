"""Multi-agent sequential expert team engine (Research -> Strategy -> Visual Suite)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from core.config import settings
from core.critic import inspect_design
from core.doc_parser import extract_text_from_file, is_document_file
from providers.llm_provider import deep_merge, generate_design_json, generate_role_text
from providers.vlm_provider import analyze_image_with_prompt
from renderers.export_renderer import export_images_to_pdf, export_images_to_zip
from renderers.html_renderer import HTMLRenderer

_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def _resolve_local_file(raw_path: str | None) -> Path | None:
    if not raw_path:
        return None
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = (settings.base_dir / candidate).resolve()
    if candidate.exists() and candidate.is_file():
        return candidate
    return None


def _resolve_template_name(
    preset: dict[str, Any],
    design_json: dict[str, Any] | None = None,
) -> str:
    templates_map = preset.get("templates")
    if isinstance(templates_map, dict) and templates_map:
        style_key = str((design_json or {}).get("style_key") or "").strip()
        if style_key and isinstance(templates_map.get(style_key), str) and templates_map[style_key].strip():
            return templates_map[style_key].strip()
        if isinstance(templates_map.get("default"), str) and templates_map["default"].strip():
            return templates_map["default"].strip()
    return str(preset.get("template") or "carousel_page_01.html").strip()


def _summarize_text(text: str, max_len: int = 240) -> str:
    """Produce a compact readable Chinese summary for team_trace status reporting."""
    lines: list[str] = []
    for raw_line in (text or "").splitlines():
        cleaned = re.sub(r"^[#>*\-\s]+", "", raw_line).strip()
        cleaned = re.sub(r"\*\*(.*?)\*\*", r"\1", cleaned)
        if cleaned:
            lines.append(cleaned)
    joined = "；".join(lines)
    if len(joined) <= max_len:
        return joined
    return joined[: max_len - 1].rstrip("；，, ") + "…"


class TeamWorkflowRunner:
    """Executes sequential multi-role expert teams and renders unified multi-page deliverables."""

    def __init__(self, renderer: HTMLRenderer | None = None) -> None:
        self.renderer = renderer or HTMLRenderer()

    async def run(
        self,
        task_id: str,
        version: int,
        preset: dict[str, Any],
        instruction: str,
        active_files: list[str],
        current_design: dict[str, Any] | None = None,
        history: list[dict[str, Any]] | None = None,
        is_revision: bool = False,
    ) -> dict[str, Any]:
        """Run expert roles serially, produce visual suite PNGs+PDF, write _report.md, and bundle .zip."""
        team_roles = preset.get("team_roles") or []
        if not isinstance(team_roles, list) or not team_roles:
            raise ValueError(f"预设 {preset.get('id')} 缺少 team_roles 配置")

        image_files: list[Path] = []
        doc_snippets: list[str] = []
        for raw_file in active_files:
            candidate = _resolve_local_file(raw_file)
            if candidate is None:
                continue
            suffix = candidate.suffix.lower()
            if suffix in _IMAGE_EXTENSIONS:
                image_files.append(candidate)
            elif is_document_file(candidate):
                extracted = extract_text_from_file(candidate, max_chars=10000)
                if extracted:
                    doc_snippets.append(f"【参考文档：{candidate.name}】\n{extracted}")

        visual_role: dict[str, Any] | None = None
        strategy_roles: list[dict[str, Any]] = []
        for role in team_roles:
            if str(role.get("output_format") or "").strip().lower() == "multi_page_json":
                visual_role = role
            else:
                strategy_roles.append(role)

        if visual_role is None:
            visual_role = {
                "role_id": "visual_producer",
                "name": "视觉制片",
                "output_format": "multi_page_json",
                "system_prompt": preset.get("system_prompt") or "请严格输出多页套图 JSON。",
            }

        context_blocks: list[str] = [f"## 用户核心需求\n{instruction}"]
        if doc_snippets:
            context_blocks.append("## 附带参考文档原文\n" + "\n\n".join(doc_snippets))
        if image_files:
            context_blocks.append(f"## 附带参考图片\n已提供 {len(image_files)} 张本地图片：{', '.join(p.name for p in image_files)}")

        if is_revision and isinstance(current_design, dict):
            prev_trace = current_design.get("team_trace") or []
            if prev_trace:
                trace_lines = [
                    f"- {item.get('role_name', '专家')}: {item.get('summary', '')}"
                    for item in prev_trace
                    if isinstance(item, dict)
                ]
                if trace_lines:
                    context_blocks.append("## 上一版本专家团结论摘要（供本次局部修改继承参考）\n" + "\n".join(trace_lines))

        team_trace: list[dict[str, Any]] = []
        report_sections: list[tuple[str, str]] = []

        # Execute upstream research / strategy / copywriting roles serially
        for role in strategy_roles:
            role_id = str(role.get("role_id") or "specialist").strip()
            role_name = str(role.get("name") or role_id).strip()
            role_sys = str(role.get("system_prompt") or f"你是{role_name}，请输出结构化中文 Markdown 分析。").strip()
            use_vision = bool(role.get("use_vision", False))

            role_user_prompt = (
                "请基于以下全部上下文，严格以你的专业视角完成本阶段输出（使用清晰的中文 Markdown 分点撰写，内容精炼、可直接供下游角色复用）：\n\n"
                + "\n\n---\n\n".join(context_blocks)
            )

            used_vision = False
            if use_vision and image_files:
                used_vision = True
                role_output = await analyze_image_with_prompt(
                    image_path=image_files[0],
                    system_prompt=role_sys,
                    user_prompt=role_user_prompt,
                )
            else:
                role_output = await generate_role_text(
                    system_prompt=role_sys,
                    user_prompt=role_user_prompt,
                )

            report_sections.append((role_name, role_output))
            context_blocks.append(f"## 上游专家【{role_name}】产出\n{role_output}")
            team_trace.append(
                {
                    "role_id": role_id,
                    "role_name": role_name,
                    "used_vision": used_vision,
                    "summary": _summarize_text(role_output),
                }
            )

        # Execute final visual producer role -> multi_page JSON -> PNGs + PDF + ZIP
        visual_role_id = str(visual_role.get("role_id") or "visual_producer").strip()
        visual_role_name = str(visual_role.get("name") or "视觉制片").strip()
        visual_sys = str(visual_role.get("system_prompt") or preset.get("system_prompt") or "").strip()
        visual_preset = {**preset, "system_prompt": visual_sys}

        visual_instruction = (
            f"用户需求：{instruction}\n\n"
            "请充分吸收以下专家团前期调研、定位、卖点与分镜文案成果，将其转化为最终统一视觉风格的 4 页高清套图 JSON：\n\n"
            + "\n\n---\n\n".join(context_blocks[1:] if len(context_blocks) > 1 else context_blocks)
        )

        # For revision runs, pass clean pages+theme while preserving upstream updated copy
        clean_prev_pages = None
        if is_revision and isinstance(current_design, dict) and current_design.get("pages"):
            clean_prev_pages = {
                "theme": current_design.get("theme", {}),
                "pages": current_design.get("pages", []),
            }

        design_json = await generate_design_json(
            preset=visual_preset,
            instruction=visual_instruction,
            current_design=clean_prev_pages,
            history=history,
            is_revision=is_revision,
        )

        shared_theme = design_json.get("theme") if isinstance(design_json.get("theme"), dict) else {}
        raw_pages = design_json.get("pages")
        if not isinstance(raw_pages, list) or not raw_pages:
            raw_pages = [design_json]

        total_pages = len(raw_pages)
        normalized_pages: list[dict[str, Any]] = []
        page_pngs: list[Path] = []
        critic_notes: list[str] = []

        for idx, raw_page in enumerate(raw_pages, start=1):
            page_dict = dict(raw_page) if isinstance(raw_page, dict) else {"title": str(raw_page)}
            page_dict.setdefault("page_no", idx)
            page_dict.setdefault("page_indicator", f"{idx:02d} / {total_pages:02d}")
            page_layout = str(page_dict.get("page_layout") or page_dict.get("layout") or "").strip().lower()
            if page_layout and "page_layout" not in page_dict:
                page_dict["page_layout"] = page_layout
            if not page_dict.get("style_key") and page_layout:
                page_dict["style_key"] = page_layout

            render_design = dict(page_dict)
            if shared_theme:
                render_design["theme"] = deep_merge(shared_theme, render_design.get("theme") or {})

            resolved_template = _resolve_template_name(preset, render_design)
            page_png = (settings.outputs_dir / f"{task_id}_v{version}_p{idx}.png").resolve()
            await self.renderer.render_to_png(
                preset=preset,
                design_json=render_design,
                output_path=page_png,
                template_override=resolved_template,
            )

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
                    resolved_template = _resolve_template_name(preset, render_design)
                    await self.renderer.render_to_png(
                        preset=preset,
                        design_json=render_design,
                        output_path=page_png,
                        template_override=resolved_template,
                    )

            normalized_pages.append(page_dict)
            page_pngs.append(page_png)

        page_titles = [
            f"P{p.get('page_no', i)}: {str(p.get('title', '')).replace(chr(10), ' ')}"
            for i, p in enumerate(normalized_pages, start=1)
        ]
        team_trace.append(
            {
                "role_id": visual_role_id,
                "role_name": visual_role_name,
                "used_vision": False,
                "summary": f"已渲染 {total_pages} 页统一视觉套图（{'；'.join(page_titles[:4])}）",
            }
        )

        # Write full analysis & campaign report (.md)
        report_path = (settings.outputs_dir / f"{task_id}_v{version}_report.md").resolve()
        report_lines: list[str] = [
            f"# {preset.get('name', '专家团协同交付报告')}（v{version}）",
            "",
            f"- **任务 ID**：`{task_id}`",
            f"- **预设 ID**：`{preset.get('id')}`",
            f"- **核心需求**：{instruction}",
            f"- **产出页数**：{total_pages} 页高清套图 + 多页 PDF",
            "",
            "---",
            "",
        ]
        for idx, (sec_title, sec_body) in enumerate(report_sections, start=1):
            report_lines.extend(
                [
                    f"## 第 {idx} 棒 · {sec_title}",
                    "",
                    sec_body.strip(),
                    "",
                    "---",
                    "",
                ]
            )

        report_lines.extend(
            [
                f"## 第 {len(report_sections) + 1} 棒 · {visual_role_name}（视觉套图分镜清单）",
                "",
            ]
        )
        for p in normalized_pages:
            p_no = p.get("page_no", "")
            p_title = str(p.get("title", "")).replace("\n", " / ")
            p_sub = str(p.get("subtitle", "")).strip()
            p_layout = p.get("page_layout") or p.get("layout") or "points"
            report_lines.append(f"### P{p_no}（版式：`{p_layout}`）：{p_title}")
            if p_sub:
                report_lines.append(f"> {p_sub}")
            for pt in (p.get("points") or p.get("bullet_points") or []):
                if isinstance(pt, dict):
                    h = pt.get("title") or pt.get("heading") or ""
                    d = pt.get("desc") or pt.get("detail") or ""
                    report_lines.append(f"- **{h}**：{d}")
            if p.get("summary_quote"):
                report_lines.append(f"- **金句总结**：{p['summary_quote']}")
            report_lines.append("")

        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text("\n".join(report_lines), encoding="utf-8")

        # Export multi-page PDF and bundle report.md + PNGs + PDF into primary .zip
        pdf_path = (settings.outputs_dir / f"{task_id}_v{version}.pdf").resolve()
        zip_path = (settings.outputs_dir / f"{task_id}_v{version}.zip").resolve()
        export_images_to_pdf(page_pngs, pdf_path)
        export_images_to_zip([report_path, *page_pngs, pdf_path], zip_path)

        output_files = {
            "zip": str(zip_path),
            "pdf": str(pdf_path),
            "report_md": str(report_path),
            "pngs": [str(p) for p in page_pngs],
        }
        critic_report = "\n".join(critic_notes) if critic_notes else f"专家团协同生成与质检完成（共 {len(team_trace)} 个角色，产出 {total_pages} 页套图）"

        return {
            "primary_output": str(zip_path),
            "report_file": str(report_path),
            "critic_report": critic_report,
            "design_json": {
                "theme": shared_theme,
                "pages": normalized_pages,
                "team_trace": team_trace,
                "report_file": str(report_path),
                "output_files": output_files,
            },
        }
