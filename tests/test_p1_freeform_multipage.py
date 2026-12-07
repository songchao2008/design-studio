"""End-to-end comparative acceptance test for multi_page render_mode: freeform."""

from __future__ import annotations

import asyncio
import json
import sys
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.config import settings
from core.database import get_task, init_db
from core.orchestrator import PresetRegistry, TaskOrchestrator
from core.server import app


async def _run_orchestrator_task(
    task_id: str,
    instruction: str,
    files: list[str] | None = None,
    is_revision: bool = False,
) -> dict:
    orchestrator = TaskOrchestrator()
    await orchestrator.execute_task(
        task_id=task_id,
        instruction=instruction,
        files=files or [],
        is_revision=is_revision,
    )
    task = await get_task(task_id)
    assert task is not None
    return task


def run_all_tests() -> None:
    asyncio.run(init_db())
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)

    # office_doc_to_ppt was upgraded to hybrid_freeform in P2 (see test_p2_hybrid_ppt.py).
    registry = PresetRegistry()
    ppt_preset = registry.get_preset("office_doc_to_ppt")
    assert ppt_preset is not None
    assert str(ppt_preset.get("render_mode") or "template") in {"template", "hybrid_freeform"}

    carousel_preset = registry.get_preset("social_carousel_suite")
    assert carousel_preset is not None
    assert carousel_preset.get("render_mode") == "freeform"

    from core import server as server_mod

    async def _noop_exec(*args, **kwargs):
        return None

    server_mod.orchestrator.execute_task = _noop_exec  # type: ignore[method-assign]

    prompt = (
        "做一套 4 页的小红书干货卡片，主题是《普通人用 AI 提效的 3 个真实场景》，"
        "整体采用暖白极简杂志风：第 1 页封面大标题，第 2 页讲“自动整理会议纪要”，"
        "第 3 页讲“一键生成商业方案 PPT”，第 4 页讲“批量制作电商详情图”并带底部互动引导。"
    )

    with TestClient(app) as client:
        create_resp = client.post(
            "/tasks",
            json={"preset_id": "social_carousel_suite", "prompt": prompt, "files": []},
        )
        assert create_resp.status_code == 200, create_resp.text
        task_id = create_resp.json()["task_id"]

        done_task = asyncio.run(_run_orchestrator_task(task_id, prompt))
        assert done_task["status"] == "done", f"Freeform multi_page task failed: {done_task.get('error')}"

        design = done_task["design"]
        assert design.get("render_mode") == "freeform"
        assert design.get("series_dna"), "Missing series_dna"

        pages = design.get("pages") or []
        page_htmls = design.get("page_htmls") or []
        assert len(pages) == 4, f"Expected 4 pages, got {len(pages)}"
        assert len(page_htmls) == 4, f"Expected 4 page_htmls, got {len(page_htmls)}"

        archetypes = [str(p.get("layout_archetype") or "").strip() for p in pages]
        for idx in range(len(archetypes) - 1):
            assert archetypes[idx] and archetypes[idx] != archetypes[idx + 1], (
                f"Adjacent pages shared layout_archetype: {archetypes}"
            )
        for html in page_htmls:
            assert "<html" in html.lower() and "</html>" in html.lower()

        output_files = design["output_files"]
        pngs = [Path(p) for p in output_files["pngs"]]
        pdf_path = Path(output_files["pdf"])
        zip_path = Path(done_task["output_file"])

        assert len(pngs) == 4
        for p in pngs:
            assert p.exists() and p.stat().st_size > 20000, f"Invalid PNG: {p}"
        assert pdf_path.exists() and pdf_path.stat().st_size > 10000
        assert zip_path.exists() and zip_path.suffix.lower() == ".zip"

        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            png_count = sum(1 for n in names if n.lower().endswith(".png"))
            pdf_count = sum(1 for n in names if n.lower().endswith(".pdf"))
            assert png_count == 4 and pdf_count == 1, f"Unexpected zip contents: {names}"

        dl_resp = client.get(f"/tasks/{task_id}/download")
        assert dl_resp.status_code == 200
        assert "zip" in dl_resp.headers.get("content-type", "").lower()

        print("freeform multi_page PASSED!")
        print(
            json.dumps(
                {
                    "task_id": task_id,
                    "zip": str(zip_path),
                    "pdf": str(pdf_path),
                    "pngs": [str(p) for p in pngs],
                    "archetypes": [
                        {
                            "page_no": p.get("page_no"),
                            "layout_archetype": p.get("layout_archetype"),
                            "title": p.get("title"),
                        }
                        for p in pages
                    ],
                    "series_dna": design.get("series_dna"),
                    "critic_report": done_task.get("critic_report"),
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    run_all_tests()
