"""Dynamic preset registry and async visual production orchestrator."""

from __future__ import annotations

import traceback
from pathlib import Path
from typing import Any

import yaml

from core.config import settings
from core.critic import inspect_design, inspect_freeform_design
from core.database import append_history, create_task as db_create_task, get_task, update_task
from core.tracks import (
    CreativeMixin,
    MediaMixin,
    PPTMixin,
    ScaleMixin,
    TemplateMixin,
)
from core.tracks.media_mixin import (
    collect_latest_files as _collect_latest_files,
    enforce_brand_html as _enforce_brand_html,
    prepare_media_assets as _prepare_media_assets,
    resolve_brand_kit_id as _resolve_brand_kit_id,
    resolve_local_file as _resolve_local_file,
)
from core.tracks.ppt_mixin import resolve_template_name_from_preset as resolve_template_name
from engines.team_engine import TeamWorkflowRunner
from engines.video_engine import VideoWorkflowRunner
from providers.image_provider import ImageProvider, generate_background_image
from providers.vlm_provider import extract_style_dna
from renderers.html_renderer import HTMLRenderer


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


class TaskOrchestrator(
    CreativeMixin,
    PPTMixin,
    ScaleMixin,
    TemplateMixin,
    MediaMixin,
):
    """Coordinates pipeline template rendering, freeform HTML synthesis, repurposing, and batch tracks."""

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

    async def create_task(
        self,
        task_id: str,
        preset_id: str,
        instruction: str,
        files: list[str] | None = None,
        brand_kit_id: str = "",
    ) -> dict[str, Any]:
        """Insert a pending task row in SQLite before async execution."""
        return await db_create_task(
            task_id=task_id,
            preset_id=preset_id,
            instruction=instruction,
            files=files or [],
            status="pending",
            brand_kit_id=brand_kit_id,
        )

    async def reply_task(
        self,
        task_id: str,
        answer: str,
        files: list[str] | None = None,
    ) -> tuple[bool, int]:
        """Record a user clarification/revision reply and transition task back to pending."""
        task = await get_task(task_id)
        if task is None:
            raise FileNotFoundError(f"任务不存在：{task_id}")
        is_revision = task["status"] == "done" or task.get("design") is not None
        await append_history(
            task_id,
            {
                "role": "user",
                "type": "revision" if is_revision else "clarify_answer",
                "content": answer,
                "files": files or [],
            },
        )
        await update_task(task_id, status="pending", clarify_question=None, error=None)
        return is_revision, int(task.get("version") or 0)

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

            await update_task(task_id, status="running", clarify_question=None, error=None)

            preset = self.registry.get_preset(task["preset_id"])
            if preset is None:
                await update_task(task_id, status="failed", error=f"未找到预设配置：{task['preset_id']}")
                return

            engine = str(preset.get("engine") or "html").strip().lower()
            video_mode = str(preset.get("video_mode") or "").strip().lower()
            cleaned_instruction = (instruction or "").strip()
            if (
                engine != "atomic"
                and not (engine == "video" and video_mode in {"bgm_mix", "voiceover_mix", "subtitle_burn"})
                and not is_revision
                and len(cleaned_instruction) < 4
            ):
                question = _build_clarify_question(preset)
                await update_task(task_id, status="need_input", clarify_question=question)
                await append_history(task_id, {"role": "assistant", "type": "clarify", "content": question})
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

            _, brand_kit, brand_prompt, brand_logo = self._resolve_brand(brand_kit_id, task, current_design)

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
            await update_task(task_id, status="failed", error=f"{exc}\n{traceback.format_exc()}")


__all__ = [
    "PresetRegistry",
    "TaskOrchestrator",
    "_enforce_brand_html",
    "_prepare_media_assets",
    "extract_style_dna",
    "generate_background_image",
    "inspect_design",
    "inspect_freeform_design",
    "resolve_template_name",
]
