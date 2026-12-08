"""FastAPI async gateway exposing the 5 symmetric Design Studio Engine APIs."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field

from core.brand_kit import get_brand_kit, list_brand_kits, save_brand_kit
from core.brief_signals import annotate_task_response
from core.config import settings
from core.consultant import consult_brief
from core.database import append_history, create_task, get_task, init_db, list_tasks, update_task
from core.orchestrator import PresetRegistry, TaskOrchestrator


registry = PresetRegistry()
orchestrator = TaskOrchestrator(registry=registry)


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Initialize SQLite schema and ensure directories exist on startup."""
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)
    await init_db()
    yield


app = FastAPI(
    title="Design Studio Engine",
    version="1.0.0",
    description="商业级视觉生产引擎（一核双壳 + 预设注册表 + Playwright 确定性渲染）",
    lifespan=lifespan,
)


class CreateTaskRequest(BaseModel):
    preset_id: str = Field(..., description="预设 ID，例如 social_xhs_cover")
    prompt: str = Field(..., description="用户设计需求描述")
    files: list[str] = Field(default_factory=list, description="可选本地素材文件路径列表")
    brand_kit_id: str = Field(default="", description="可选品牌资产库 ID，例如 demo_coffee")


class ReplyTaskRequest(BaseModel):
    answer: str = Field(..., description="补充追问回答或局部修改指令")
    files: list[str] = Field(default_factory=list, description="可选新增或替换的本地素材路径")


class RepurposeTaskRequest(BaseModel):
    target_formats: list[str] = Field(
        default_factory=list,
        description="目标多端尺寸列表，例如 ['wechat_16_9', 'moments_1_1'] 或 ['1200x1600']",
    )
    formats: list[str] = Field(default_factory=list, description="target_formats 可选别名")


class ConsultBriefRequest(BaseModel):
    message: str = Field(..., description="用户自然语言设计想法或对选择题的回复（如 '1A 2B'）")
    session_id: str = Field(default="", description="多轮引导会话 ID（首轮留空，第 2 轮传入上一轮返回的 session_id）")
    files: list[str] = Field(default_factory=list, description="可选已上传的本地素材文件路径列表")
    brand_kit_id: str = Field(default="", description="可选品牌资产库 ID，用于锁定品牌规范")


def _serialize_task(task: dict[str, Any]) -> dict[str, Any]:
    """Format a database task row into a clean REST API response payload."""
    return {
        "task_id": task["task_id"],
        "preset_id": task["preset_id"],
        "status": task["status"],
        "version": task["version"],
        "output_file": task["output_file"],
        "clarify_question": task["clarify_question"],
        "critic_report": task["critic_report"],
        "error": task["error"],
        "design_json": task.get("design"),
        "history": task.get("history", []),
        "created_at": task["created_at"],
        "updated_at": task["updated_at"],
    }


@app.get("/", include_in_schema=False)
async def root_redirect() -> RedirectResponse:
    """Redirect browser visits on root path to interactive Swagger docs."""
    return RedirectResponse(url="/docs")


@app.get("/health")
async def health_check() -> dict[str, str]:
    """Health check endpoint."""
    return {"status": "ok", "service": "design-studio-engine"}


@app.get("/presets")
async def list_presets(category: str | None = Query(default=None, description="按分类过滤预设")) -> dict[str, Any]:
    """List available design presets dynamically loaded from presets/*.yaml."""
    items = registry.list_presets(category=category)
    return {"presets": items, "count": len(items)}


@app.get("/brand-kits")
async def list_brand_kit_endpoint() -> dict[str, Any]:
    """List all brand kits (palette, fonts, signature, logo availability)."""
    items = list_brand_kits()
    return {"brand_kits": items, "count": len(items)}


@app.post("/brand-kits")
async def save_brand_kit_endpoint(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Create or overwrite a brand kit YAML from a JSON body."""
    try:
        saved = save_brand_kit(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "brand_kit": saved, "message": f"品牌资产 '{saved['id']}' 已保存。"}


@app.post("/consult")
async def consult_design_brief_endpoint(payload: ConsultBriefRequest) -> dict[str, Any]:
    """Diagnose user design intent, guide with A/B/C options if vague, and translate into a pro Brief."""
    presets = registry.list_presets()
    return await consult_brief(
        user_message=payload.message,
        session_id=payload.session_id,
        files=payload.files,
        presets=presets,
        brand_kit_id=payload.brand_kit_id,
    )


@app.post("/tasks")
async def create_design_task(
    payload: CreateTaskRequest,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    """Create a new async design task and immediately return task_id."""
    preset = registry.get_preset(payload.preset_id)
    if preset is None:
        raise HTTPException(
            status_code=404,
            detail=f"未找到预设 '{payload.preset_id}'，请先调用 GET /presets 查询可用预设。",
        )

    brand_kit_id = (payload.brand_kit_id or "").strip()
    if brand_kit_id and get_brand_kit(brand_kit_id) is None:
        raise HTTPException(
            status_code=404,
            detail=f"未找到品牌资产 '{brand_kit_id}'，请先调用 GET /brand-kits 查询或 POST /brand-kits 创建。",
        )

    task_id = f"task_{uuid.uuid4().hex[:12]}"
    created = await create_task(
        task_id=task_id,
        preset_id=payload.preset_id,
        instruction=payload.prompt,
        files=payload.files,
        status="pending",
        brand_kit_id=brand_kit_id,
    )

    background_tasks.add_task(
        orchestrator.execute_task,
        task_id=task_id,
        instruction=payload.prompt,
        files=payload.files,
        is_revision=False,
        brand_kit_id=brand_kit_id,
    )

    return annotate_task_response(
        {
            "task_id": created["task_id"],
            "preset_id": created["preset_id"],
            "status": created["status"],
            "version": created["version"],
            "brand_kit_id": brand_kit_id,
            "message": "任务已创建，正在后台处理中，请轮询 GET /tasks/{task_id}。",
        },
        prompt=payload.prompt,
        brand_kit_id=brand_kit_id,
        files=payload.files,
    )


@app.get("/tasks/{task_id}")
async def get_design_task(task_id: str) -> dict[str, Any]:
    """Query current task status, clarify question, critic report, and output path."""
    task = await get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务不存在：{task_id}")
    return _serialize_task(task)


@app.post("/tasks/{task_id}/reply")
async def reply_design_task(
    task_id: str,
    payload: ReplyTaskRequest,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    """Answer clarification question or submit partial revision instructions."""
    task = await get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务不存在：{task_id}")

    current_status = task["status"]
    if current_status in {"pending", "running"}:
        raise HTTPException(
            status_code=409,
            detail=f"任务当前处于 '{current_status}' 状态，请等待当前轮次完成后再提交指令。",
        )

    is_revision = current_status == "done" or task.get("design") is not None

    await append_history(
        task_id,
        {
            "role": "user",
            "type": "revision" if is_revision else "clarify_answer",
            "content": payload.answer,
            "files": payload.files,
        },
    )

    # Synchronously transition to pending before background task starts to prevent polling race
    updated = await update_task(
        task_id,
        status="pending",
        clarify_question=None,
        error=None,
    )

    background_tasks.add_task(
        orchestrator.execute_task,
        task_id=task_id,
        instruction=payload.answer,
        files=payload.files,
        is_revision=is_revision,
    )

    return {
        "task_id": task_id,
        "status": updated["status"] if updated else "pending",
        "is_revision": is_revision,
        "previous_version": task["version"],
        "message": "已接收交互指令并入队重绘，请轮询 GET /tasks/{task_id}。",
    }


_DOWNLOAD_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".zip": "application/zip",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".pdf": "application/pdf",
    ".mp4": "video/mp4",
    ".md": "text/markdown; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".srt": "application/x-subrip; charset=utf-8",
    ".ass": "text/plain; charset=utf-8",
}


def _output_path_to_url(raw_path: str | Path | None) -> str | None:
    """Convert an existing file path under outputs/ into a safe /api/outputs/... URL."""
    if not raw_path:
        return None
    try:
        target = Path(raw_path).resolve()
        root = settings.outputs_dir.resolve()
        if not target.is_relative_to(root) or not target.exists() or not target.is_file():
            return None
        rel = target.relative_to(root).as_posix()
        return f"/api/outputs/{rel}"
    except Exception:
        return None


def _collect_downloads_for_version(
    task_id: str,
    primary_file: str | None,
    output_files: dict[str, Any] | None,
    is_latest: bool,
) -> dict[str, str]:
    """Build downloadable format links from primary_file + output_files."""
    downloads: dict[str, str] = {}
    if is_latest:
        downloads["primary"] = f"/tasks/{task_id}/download"
    else:
        primary_url = _output_path_to_url(primary_file)
        if primary_url:
            downloads["primary"] = primary_url

    if isinstance(output_files, dict):
        for fmt_key in ("pptx", "pdf", "zip", "mp4", "md"):
            url = _output_path_to_url(output_files.get(fmt_key))
            if url:
                downloads[fmt_key] = url
        pngs = output_files.get("pngs")
        if isinstance(pngs, list) and pngs:
            first_png = _output_path_to_url(pngs[0])
            if first_png:
                downloads["png"] = first_png

    if primary_file:
        ext = Path(primary_file).suffix.lower().lstrip(".")
        p_url = _output_path_to_url(primary_file)
        if p_url and ext and ext not in downloads:
            downloads[ext] = p_url
    return downloads


def _build_gallery_task_entry(
    task: dict[str, Any],
    presets_map: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Normalize a DB task row with multi-version & multi-page preview metadata for /gallery."""
    task_id = task["task_id"]
    preset_id = task["preset_id"]
    preset_meta = presets_map.get(preset_id) or {}
    if preset_id == "repurpose_design":
        preset_name = "一稿多端尺寸裂变"
        engine = "repurpose"
        category = "规模裂变"
    else:
        preset_name = str(preset_meta.get("name") or preset_id)
        engine = str(preset_meta.get("engine") or "html")
        category = str(preset_meta.get("category") or "")

    history = task.get("history") or []
    user_prompts = [
        str(item.get("content") or "").strip()
        for item in history
        if item.get("role") == "user" and str(item.get("content") or "").strip()
    ]
    prompt_preview = " · ".join(user_prompts)

    design = task.get("design") if isinstance(task.get("design"), dict) else {}
    latest_version = int(task.get("version") or 0)
    version_map: dict[int, dict[str, Any]] = {}

    for entry in history:
        if entry.get("type") not in {"render_done", "atomic_done"}:
            continue
        ver = int(entry.get("version") or 0)
        if ver <= 0:
            continue
        out_file = entry.get("output_file")
        out_files = entry.get("output_files") if isinstance(entry.get("output_files"), dict) else {}
        pages: list[dict[str, Any]] = []
        pngs = out_files.get("pngs") if isinstance(out_files.get("pngs"), list) else []
        for idx, p in enumerate(pngs, start=1):
            u = _output_path_to_url(p)
            if u:
                pages.append({"page_no": idx, "url": u, "label": f"P{idx}"})
        if not pages and out_file and str(out_file).lower().endswith(".png"):
            u = _output_path_to_url(out_file)
            if u:
                pages.append({"page_no": 1, "url": u, "label": f"v{ver}"})
        if not pages and entry.get("keyframe_file"):
            u = _output_path_to_url(entry.get("keyframe_file"))
            if u:
                pages.append({"page_no": 1, "url": u, "label": "首帧"})
        thumb = pages[0]["url"] if pages else None
        version_map[ver] = {
            "version": ver,
            "thumbnail_url": thumb,
            "pages": pages,
            "downloads": _collect_downloads_for_version(task_id, out_file, out_files, ver == latest_version),
        }

    # Reconcile latest design_json outputs (authoritative for variants/pages)
    if latest_version > 0:
        cur_out_files = design.get("output_files") if isinstance(design.get("output_files"), dict) else {}
        cur_primary = task.get("output_file")
        cur_pages: list[dict[str, Any]] = []
        if isinstance(design.get("variants"), list):
            for idx, v in enumerate(design["variants"], start=1):
                if isinstance(v, dict):
                    u = _output_path_to_url(v.get("png_path"))
                    if u:
                        lbl = f"{v.get('format', f'V{idx}')} ({v.get('width')}×{v.get('height')})"
                        cur_pages.append({"page_no": idx, "url": u, "label": lbl})
        if not cur_pages and isinstance(cur_out_files.get("pngs"), list):
            for idx, p in enumerate(cur_out_files["pngs"], start=1):
                u = _output_path_to_url(p)
                if u:
                    cur_pages.append({"page_no": idx, "url": u, "label": f"P{idx}"})
        if not cur_pages and cur_primary and str(cur_primary).lower().endswith(".png"):
            u = _output_path_to_url(cur_primary)
            if u:
                cur_pages.append({"page_no": 1, "url": u, "label": f"v{latest_version}"})
        if not cur_pages and design.get("keyframe_file"):
            u = _output_path_to_url(design.get("keyframe_file"))
            if u:
                cur_pages.append({"page_no": 1, "url": u, "label": "首帧"})
        existing = version_map.get(latest_version) or {"version": latest_version, "pages": []}
        pages_final = cur_pages or existing.get("pages") or []
        version_map[latest_version] = {
            "version": latest_version,
            "thumbnail_url": pages_final[0]["url"] if pages_final else existing.get("thumbnail_url"),
            "pages": pages_final,
            "downloads": _collect_downloads_for_version(task_id, cur_primary, cur_out_files, True),
        }

    versions = [version_map[k] for k in sorted(version_map.keys())]
    latest_meta = versions[-1] if versions else {"thumbnail_url": None, "pages": [], "downloads": {}}
    return {
        "task_id": task_id,
        "preset_id": preset_id,
        "preset_name": preset_name,
        "engine": engine,
        "category": category,
        "status": task["status"],
        "version": latest_version,
        "versions": versions,
        "version_numbers": [v["version"] for v in versions],
        "prompt": prompt_preview,
        "brand_kit_id": str(design.get("brand_kit_id") or ""),
        "thumbnail_url": latest_meta.get("thumbnail_url"),
        "pages": latest_meta.get("pages") or [],
        "downloads": latest_meta.get("downloads") or {},
        "critic_report": task.get("critic_report"),
        "error": task.get("error"),
        "created_at": task.get("created_at"),
        "updated_at": task.get("updated_at"),
    }


@app.post("/tasks/{task_id}/repurpose")
async def repurpose_design_task(
    task_id: str,
    payload: RepurposeTaskRequest,
) -> dict[str, Any]:
    """Repurpose a finished design task into multiple aspect ratios and bundle into a ZIP."""
    formats = payload.target_formats or payload.formats
    try:
        return await orchestrator.repurpose_task(source_task_id=task_id, target_formats=formats)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/outputs/{file_path:path}", include_in_schema=False)
async def serve_output_asset(file_path: str) -> FileResponse:
    """Safely serve generated PNG/PDF/PPTX/ZIP/MP4 assets stored inside outputs/."""
    outputs_root = settings.outputs_dir.resolve()
    target = (outputs_root / file_path).resolve()
    if not target.is_relative_to(outputs_root) or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"资产文件不存在：{file_path}")
    media_type = _DOWNLOAD_MEDIA_TYPES.get(target.suffix.lower(), "application/octet-stream")
    return FileResponse(path=str(target), media_type=media_type, filename=target.name)


@app.get("/gallery", include_in_schema=False)
async def gallery_page() -> FileResponse:
    """Serve the zero-dependency standalone Web Gallery UI."""
    gallery_html = (settings.base_dir / "web" / "gallery.html").resolve()
    if not gallery_html.exists():
        raise HTTPException(status_code=404, detail="Web 画廊页面 web/gallery.html 不存在。")
    return FileResponse(path=str(gallery_html), media_type="text/html; charset=utf-8")


@app.get("/api/gallery/tasks")
async def list_gallery_tasks(
    preset_id: str | None = Query(default=None, description="按 preset_id 过滤"),
    engine: str | None = Query(default=None, description="按引擎类型过滤"),
    status: str | None = Query(default=None, description="按任务状态过滤"),
    q: str | None = Query(default=None, description="关键词搜索（task_id / 预设 / 文案）"),
    limit: int = Query(default=100, ge=1, le=300, description="返回数量上限"),
) -> dict[str, Any]:
    """Return historical tasks ordered by creation time desc with thumbnails, versions, and downloads."""
    raw_tasks = await list_tasks(limit=300)
    presets_map = registry.load_all()
    keyword = (q or "").strip().lower()

    entries: list[dict[str, Any]] = []
    seen_presets: dict[str, str] = {}
    engines_set: set[str] = set()

    for row in raw_tasks:
        entry = _build_gallery_task_entry(row, presets_map)
        seen_presets[entry["preset_id"]] = entry["preset_name"]
        if entry["engine"]:
            engines_set.add(entry["engine"])

        if preset_id and entry["preset_id"] != preset_id:
            continue
        if engine and entry["engine"] != engine:
            continue
        if status and entry["status"] != status:
            continue
        if keyword:
            hay = f"{entry['task_id']} {entry['preset_id']} {entry['preset_name']} {entry['prompt']}".lower()
            if keyword not in hay:
                continue
        entries.append(entry)
        if len(entries) >= limit:
            break

    return {
        "tasks": entries,
        "count": len(entries),
        "presets": [{"id": pid, "name": pname} for pid, pname in sorted(seen_presets.items())],
        "engines": sorted(engines_set),
    }


@app.get("/tasks/{task_id}/download")
async def download_design_asset(task_id: str) -> FileResponse:
    """Download the latest rendered asset (.png, .zip, .pptx, .pdf, .mp4, .md) for a completed task."""
    task = await get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"任务不存在：{task_id}")

    output_file = task.get("output_file")
    if not output_file:
        raise HTTPException(status_code=400, detail=f"任务尚未生成成品文件，当前状态：{task['status']}")

    file_path = Path(output_file).resolve()
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail=f"成品文件不存在：{file_path}")

    media_type = _DOWNLOAD_MEDIA_TYPES.get(file_path.suffix.lower(), "application/octet-stream")
    return FileResponse(
        path=str(file_path),
        media_type=media_type,
        filename=file_path.name,
    )
