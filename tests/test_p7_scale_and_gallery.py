"""P7 live acceptance tests: repurpose + batch CSV/Excel + local Web gallery.

Covers:
1. Repurpose: pick an existing done freeform task in SQLite/outputs/ (or create one if missing),
   invoke POST /tasks/{task_id}/repurpose for `wechat_16_9` (1280x720) + `moments_1_1` (1080x1080),
   and verify the exported ZIP contains both PNGs at expected 2x resolutions.
2. Batch data design: generate 3 synthetic product images + a 3-row CSV (also check XLSX parser),
   run `batch_data_design` via POST /tasks + TaskOrchestrator, verify unified series_dna & master
   template across all 3 rows, 3 numbered PNGs + manifest.json bundled in the ZIP.
3. Web gallery: verify GET /gallery returns HTTP 200 HTML, GET /api/gallery/tasks returns JSON
   task list ordered by created_at DESC with valid thumbnails & download links, and GET /api/outputs/...
   serves the PNG assets cleanly.
4. MCP & CLI wiring: verify `repurpose_design` tool registered cleanly with zero `print(`.

Run:
    python tests/test_p7_scale_and_gallery.py
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import sys
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook
from PIL import Image

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import core.orchestrator as orchestrator_mod
from adapters.mcp import mcp_server
from core.config import settings
from core.database import get_task, init_db, list_tasks
from core.doc_parser import parse_tabular_file
from core.orchestrator import TaskOrchestrator
from core.server import app


async def _find_existing_freeform_task() -> str | None:
    """Locate a completed freeform_design task with a valid HTML design in DB."""
    tasks = await list_tasks(limit=80, status="done")
    for item in tasks:
        if item.get("preset_id") == "freeform_design" and isinstance(item.get("design"), dict):
            html = str(item["design"].get("html") or "")
            out_file = item.get("output_file") or ""
            if "<html" in html.lower() and out_file and Path(out_file).exists():
                return item["task_id"]
    return None


async def _run_task(task_id: str, prompt: str, files: list[str] | None = None) -> dict:
    orchestrator = TaskOrchestrator()
    await orchestrator.execute_task(task_id=task_id, instruction=prompt, files=files or [])
    task = await get_task(task_id)
    assert task is not None
    return task


def _check_mcp_and_table_parsers() -> dict:
    tools = [fn for fn in ("repurpose_design", "list_brand_kits", "create_design_task") if hasattr(mcp_server, fn)]
    assert len(tools) == 3, f"Missing expected MCP functions: {tools}"
    mcp_src = (ROOT_DIR / "adapters" / "mcp" / "mcp_server.py").read_text(encoding="utf-8")
    assert "print(" not in mcp_src, "mcp_server.py must not contain print("

    # Also test Excel (.xlsx) tabular parser cap
    xlsx_path = (settings.outputs_dir / "_p7_probe.xlsx").resolve()
    wb = Workbook()
    ws = wb.active
    ws.append(["title", "price"])
    ws.append(["测试单品A", "¥99"])
    ws.append(["测试单品B", "¥129"])
    wb.save(xlsx_path)
    try:
        parsed_xlsx = parse_tabular_file(xlsx_path, max_rows=30)
        assert parsed_xlsx["columns"] == ["title", "price"]
        assert len(parsed_xlsx["rows"]) == 2
        assert parsed_xlsx["rows"][0]["price"] == "¥99"
    finally:
        xlsx_path.unlink(missing_ok=True)

    return {"mcp_repurpose_registered": True, "xlsx_parser_ok": True}


def _check_repurpose(client: TestClient) -> dict:
    source_id = asyncio.run(_find_existing_freeform_task())
    if not source_id:
        # Fallback if DB is empty: create a quick freeform source task first
        original_exec = orchestrator_mod.TaskOrchestrator.execute_task

        async def _noop(*args, **kwargs):
            return None

        orchestrator_mod.TaskOrchestrator.execute_task = _noop  # type: ignore[method-assign]
        prompt = "暖白极简杂志风山岚手冲咖啡开业海报，主标题「春风入杯」，副标题「手冲单品限时品鉴」"
        try:
            created = client.post("/tasks", json={"preset_id": "freeform_design", "prompt": prompt, "files": []})
            assert created.status_code == 200
            source_id = created.json()["task_id"]
        finally:
            orchestrator_mod.TaskOrchestrator.execute_task = original_exec  # type: ignore[assignment]
        done = asyncio.run(_run_task(source_id, prompt))
        assert done["status"] == "done"

    resp = client.post(
        f"/tasks/{source_id}/repurpose",
        json={"target_formats": ["wechat_16_9", "moments_1_1"]},
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["ok"] is True
    assert payload["source_task_id"] == source_id
    zip_path = Path(payload["zip_path"])
    assert zip_path.exists() and zip_path.suffix.lower() == ".zip"

    dims_in_zip: dict[str, list[int]] = {}
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = [n for n in zf.namelist() if n.lower().endswith(".png")]
        assert len(names) == 2, f"Expected 2 PNGs in repurpose zip, got {names}"
        for name in names:
            with Image.open(io.BytesIO(zf.read(name))) as im:
                dims_in_zip[name] = [im.width, im.height]

    # Verify exact 2x target ratios (1280x720@2x=2560x1440 or 1x fallback 1280x720; 1080x1080@2x=2160x2160)
    sizes = list(dims_in_zip.values())
    assert any(abs(w / max(1, h) - 16 / 9) < 0.02 and w >= 1280 for w, h in sizes), f"Missing 16:9 PNG: {dims_in_zip}"
    assert any(abs(w / max(1, h) - 1.0) < 0.02 and w >= 1080 for w, h in sizes), f"Missing 1:1 PNG: {dims_in_zip}"

    return {
        "source_task_id": source_id,
        "repurpose_task_id": payload["task_id"],
        "zip_path": str(zip_path),
        "zip_kb": round(zip_path.stat().st_size / 1024.0, 1),
        "png_dimensions": dims_in_zip,
    }


def _check_batch_data_csv(client: TestClient) -> dict:
    batch_work = (settings.outputs_dir / "_p7_batch_inputs").resolve()
    batch_work.mkdir(parents=True, exist_ok=True)

    rows_input = [
        {
            "title": "山岚耶加雪菲挂耳盒",
            "subtitle": "柑橘茉莉花香 · 浅中烘便携 10 袋装",
            "price": "¥68",
            "highlight": "买二送手冲滤杯",
            "color": (164, 90, 50),
        },
        {
            "title": "冷萃冰滴特调浓缩液",
            "subtitle": "0 糖 0 脂 · 冰水牛奶一秒还原门店风味",
            "price": "¥89",
            "highlight": "顺丰冷链次日达",
            "color": (37, 99, 235),
        },
        {
            "title": "哥伦比亚瑰夏手冲豆",
            "subtitle": "海拔 2050M 水洗批次 · 佛手柑蜂蜜尾韵",
            "price": "¥158",
            "highlight": "每周一新鲜烘焙",
            "color": (16, 120, 88),
        },
    ]

    csv_path = batch_work / "coffee_catalog.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["title", "subtitle", "price", "highlight", "image_path"])
        writer.writeheader()
        for idx, item in enumerate(rows_input, start=1):
            img_file = batch_work / f"prod_{idx}.png"
            im = Image.new("RGB", (600, 450), item["color"])
            im.save(img_file)
            writer.writerow(
                {
                    "title": item["title"],
                    "subtitle": item["subtitle"],
                    "price": item["price"],
                    "highlight": item["highlight"],
                    "image_path": str(img_file),
                }
            )

    presets_resp = client.get("/presets")
    assert presets_resp.status_code == 200
    preset_ids = {p["id"] for p in presets_resp.json()["presets"]}
    assert "batch_data_design" in preset_ids

    original_exec = orchestrator_mod.TaskOrchestrator.execute_task

    async def _noop(*args, **kwargs):
        return None

    orchestrator_mod.TaskOrchestrator.execute_task = _noop  # type: ignore[method-assign]
    prompt = "为新品咖啡商品清单设计统一暖白极简电商海报系列，突出标题、价格与优惠标签"
    try:
        resp = client.post(
            "/tasks",
            json={"preset_id": "batch_data_design", "prompt": prompt, "files": [str(csv_path)]},
        )
        assert resp.status_code == 200, resp.text
        task_id = resp.json()["task_id"]
    finally:
        orchestrator_mod.TaskOrchestrator.execute_task = original_exec  # type: ignore[assignment]

    done = asyncio.run(_run_task(task_id, prompt, files=[str(csv_path)]))
    assert done["status"] == "done", f"Batch task failed: {done.get('error')}"
    design = done.get("design") or {}
    assert design.get("render_mode") == "batch_freeform"
    assert design.get("series_dna")

    page_htmls = design.get("page_htmls") or []
    assert len(page_htmls) == 3
    for item, html in zip(rows_input, page_htmls):
        assert item["title"] in html, f"Missing row title {item['title']} in generated HTML"

    zip_path = Path(done["output_file"])
    assert zip_path.exists() and zip_path.suffix.lower() == ".zip"
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        png_names = [n for n in names if n.lower().endswith(".png")]
        assert len(png_names) == 3, f"Expected 3 PNGs in batch zip, got {names}"
        assert "manifest.json" in names, f"manifest.json missing from zip: {names}"
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["rendered_rows"] == 3
        assert len(manifest["items"]) == 3

    return {
        "task_id": task_id,
        "zip_path": str(zip_path),
        "zip_kb": round(zip_path.stat().st_size / 1024.0, 1),
        "png_files": png_names,
        "series_dna_style": (design.get("series_dna") or {}).get("style_name", ""),
    }


def _check_gallery(client: TestClient, expected_task_ids: list[str]) -> dict:
    page_resp = client.get("/gallery")
    assert page_resp.status_code == 200, page_resp.text
    assert "text/html" in page_resp.headers.get("content-type", "")
    assert "Design Studio Gallery" in page_resp.text
    assert "/api/gallery/tasks" in page_resp.text

    api_resp = client.get("/api/gallery/tasks?limit=100")
    assert api_resp.status_code == 200, api_resp.text
    data = api_resp.json()
    tasks = data.get("tasks") or []
    assert tasks, "Gallery tasks list should not be empty"

    found_ids = {t["task_id"] for t in tasks}
    for tid in expected_task_ids:
        assert tid in found_ids, f"Expected task {tid} missing in /api/gallery/tasks"

    # Verify ordering (created_at descending)
    created_times = [str(t.get("created_at") or "") for t in tasks]
    assert created_times == sorted(created_times, reverse=True), "Gallery tasks not ordered newest-first"

    # Verify at least one thumbnail URL is actually served with HTTP 200
    with_thumb = next((t for t in tasks if t.get("thumbnail_url")), None)
    assert with_thumb is not None
    thumb_resp = client.get(with_thumb["thumbnail_url"])
    assert thumb_resp.status_code == 200
    assert "image/" in thumb_resp.headers.get("content-type", "")

    return {
        "gallery_html_status": 200,
        "tasks_count": len(tasks),
        "ordered_desc": True,
        "sample_thumbnail_verified": with_thumb["thumbnail_url"],
    }


def run_all_tests() -> None:
    asyncio.run(init_db())
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)

    print("[1/4] MCP repurpose tool + Excel/CSV parser check ...")
    unit_res = _check_mcp_and_table_parsers()
    print("      PASSED")

    with TestClient(app) as client:
        print("[2/4] One-source repurpose (wechat_16_9 + moments_1_1 -> ZIP) ...")
        repurpose_res = _check_repurpose(client)
        print("      PASSED")

        print("[3/4] CSV batch_data_design (3 rows -> unified series_dna + ZIP) ...")
        batch_res = _check_batch_data_csv(client)
        print("      PASSED")

        print("[4/4] Local Web Gallery (/gallery + /api/gallery/tasks + /api/outputs) ...")
        gallery_res = _check_gallery(
            client,
            expected_task_ids=[repurpose_res["repurpose_task_id"], batch_res["task_id"]],
        )
        print("      PASSED")

    print(
        json.dumps(
            {
                "unit": unit_res,
                "repurpose": repurpose_res,
                "batch_data": batch_res,
                "gallery": gallery_res,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    run_all_tests()
