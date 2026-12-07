"""Atomic image ops, video/team delegation, and deterministic HTML template pipeline tracks."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.config import settings
from core.database import append_history, update_task
from core.tracks.media_mixin import resolve_local_file
from core.tracks.ppt_mixin import resolve_template_name_from_preset
from providers.image_provider import cutout_and_whitebg, remove_watermark, smart_crop
from providers.llm_provider import deep_merge, generate_design_json
from providers.vlm_provider import detect_subject_box, detect_watermark_boxes


class TemplateMixin:
    """Mixin implementing atomic, video delegation, expert-team delegation, and YAML+Jinja2 tracks."""

    async def _execute_atomic_track(
        self,
        task: dict[str, Any],
        preset: dict[str, Any],
        effective_instruction: str,
        active_files: list[str],
    ) -> None:
        """Execute deterministic/VLM-guided atomic image operations (cutout, crop, watermark removal)."""
        task_id = task["task_id"]
        src_path = resolve_local_file(active_files[0] if active_files else None)
        if src_path is None:
            question = "原子修图任务必须传入本地图片路径（请通过 --files / files 提供待处理图片）。"
            await update_task(task_id, status="need_input", clarify_question=question)
            await append_history(task_id, {"role": "assistant", "type": "clarify", "content": question})
            return

        atomic_op = str(preset.get("atomic_op") or "").strip().lower()
        next_version = int(task.get("version") or 0) + 1
        output_path = (settings.outputs_dir / f"{task_id}_v{next_version}.png").resolve()

        if atomic_op == "cutout_whitebg":
            white_bg = not any(k in effective_instruction for k in ("透明底", "仅抠图", "不要白底"))
            atomic_dir = (settings.outputs_dir / f"{task_id}_v{next_version}_atomic").resolve()
            res = cutout_and_whitebg(src_path, atomic_dir, white_bg=white_bg)
            output_path.write_bytes(Path(res["output_file"]).read_bytes())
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
            saved_design = {"atomic_op": atomic_op, "target_ratio": target_ratio, "focus_box": focus_box}
            critic_report = f"已定位主体边界框 {focus_box}，无损裁剪为 {target_ratio} 比例。"
        elif atomic_op == "remove_watermark":
            boxes = await detect_watermark_boxes(src_path, instruction=effective_instruction)
            remove_watermark(src_path, boxes, output_path)
            saved_design = {"atomic_op": atomic_op, "boxes": boxes, "erased_count": len(boxes)}
            critic_report = (
                f"VLM 定位到 {len(boxes)} 处水印/杂物区域，已使用 OpenCV Telea 算法无痕修复。"
                if boxes
                else "VLM 未检测到明显水印区域，已输出原图副本。"
            )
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
                await update_task(task_id, status="need_input", clarify_question=question)
                await append_history(task_id, {"role": "assistant", "type": "clarify", "content": question})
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
            bg_path = await self._generate_bg_image(
                prompt=bg_prompt,
                width=width,
                height=height,
                output_path=bg_target,
                theme=design_json.get("theme"),
            )

        product_path: Path | None = None
        if active_files:
            candidate = resolve_local_file(active_files[0])
            if candidate is not None:
                product_path = await self.image_provider.remove_background(
                    image_path=candidate,
                    output_dir=settings.outputs_dir,
                    task_id=task_id,
                )

        next_version = int(task.get("version") or 0) + 1
        output_path = (settings.outputs_dir / f"{task_id}_v{next_version}.png").resolve()
        resolved_template = resolve_template_name_from_preset(preset, design_json)

        await self.renderer.render_to_png(
            preset=preset,
            design_json=design_json,
            output_path=output_path,
            background_image_path=bg_path,
            product_image_path=product_path,
            template_override=resolved_template,
        )

        critic_feedback_notes: list[str] = []
        for round_idx in range(2):
            inspection = await self._inspect_template(output_path, design_json)
            feedback = str(inspection.get("feedback", "")).strip()
            if feedback:
                critic_feedback_notes.append(f"[第{round_idx + 1}轮] {feedback}")
            patch = inspection.get("patch") or {}
            if inspection.get("passed", True) or not isinstance(patch, dict) or not patch:
                break
            design_json = deep_merge(design_json, patch)
            resolved_template = resolve_template_name_from_preset(preset, design_json)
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
