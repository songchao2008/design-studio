"""End-to-end automated acceptance tests for P2 Multi-Agent Expert Team Engine."""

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
from core.orchestrator import TaskOrchestrator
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

    # Prevent duplicate background run while keeping FastAPI HTTP routes active
    from core import server as server_mod

    async def _noop_exec(*args, **kwargs):
        return None

    server_mod.orchestrator.execute_task = _noop_exec  # type: ignore[method-assign]

    with TestClient(app) as client:
        # 1. Verify /presets returns all 15 presets including the 2 new team presets
        resp = client.get("/presets")
        assert resp.status_code == 200, f"GET /presets failed: {resp.text}"
        presets = resp.json()["presets"]
        preset_map = {p["id"]: p for p in presets}
        print(f"[1/3] /presets count = {len(presets)}, ids = {sorted(preset_map)}")
        assert len(presets) == 15, f"Expected 15 presets, got {len(presets)}: {sorted(preset_map)}"
        assert preset_map["team_ecom_competitor_suite"]["engine"] == "team"
        assert preset_map["team_brand_marketing_kit"]["engine"] == "team"

        # 2. Execute team_brand_marketing_kit end-to-end with real MiniMax LLM & VLM
        prompt = "为一款主打 0 糖低卡的东方草本气泡水品牌策划新品上市营销方案，并输出 4 页小红书推广套图"
        create_resp = client.post(
            "/tasks",
            json={"preset_id": "team_brand_marketing_kit", "prompt": prompt, "files": []},
        )
        assert create_resp.status_code == 200, create_resp.text
        task_id = create_resp.json()["task_id"]

        task_v1 = asyncio.run(_run_orchestrator_task(task_id, prompt))
        assert task_v1["status"] == "done", f"Team task v1 failed: {task_v1.get('error')}"

        # Verify GET /tasks/{task_id} exposes team_trace & report_file cleanly
        status_resp = client.get(f"/tasks/{task_id}")
        assert status_resp.status_code == 200
        status_payload = status_resp.json()
        design = status_payload["design_json"]
        team_trace = design.get("team_trace", [])
        assert len(team_trace) == 3, f"Expected 3 team_trace entries, got {len(team_trace)}"
        for item in team_trace:
            assert item.get("role_name") and item.get("summary"), f"Incomplete trace entry: {item}"

        report_path = Path(design["report_file"])
        assert report_path.exists() and report_path.name.endswith("_report.md")
        report_text = report_path.read_text(encoding="utf-8")
        assert len(report_text.strip()) > 200, "Generated _report.md is unexpectedly short"
        assert "品牌策略师" in report_text and "营销策划总监" in report_text

        output_files = design["output_files"]
        pngs = [Path(p) for p in output_files["pngs"]]
        pdf_path = Path(output_files["pdf"])
        zip_path = Path(status_payload["output_file"])

        assert len(pngs) == 4, f"Expected 4 PNG images, got {len(pngs)}"
        for p in pngs:
            assert p.exists() and p.stat().st_size > 10000, f"Missing/invalid PNG: {p}"
        assert pdf_path.exists() and pdf_path.stat().st_size > 10000
        assert zip_path.exists() and zip_path.suffix.lower() == ".zip"

        # Unzip and inspect contents of .zip
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            md_files = [n for n in names if n.lower().endswith(".md")]
            png_files = [n for n in names if n.lower().endswith(".png")]
            pdf_files = [n for n in names if n.lower().endswith(".pdf")]
            assert len(md_files) == 1, f"Expected 1 .md report in ZIP, got {names}"
            assert len(png_files) == 4, f"Expected 4 .png images in ZIP, got {names}"
            assert len(pdf_files) == 1, f"Expected 1 .pdf in ZIP, got {names}"

        dl_resp = client.get(f"/tasks/{task_id}/download")
        assert dl_resp.status_code == 200
        assert "zip" in dl_resp.headers.get("content-type", "").lower()
        print(f"[2/3] team_brand_marketing_kit v1 PASSED: zip={zip_path}, report={report_path}, pngs={len(pngs)}")

        # 3. Verify reply multi-turn revision retains team_trace context & produces v2
        reply_prompt = "把目标受众微调为注重轻养生的 25-35 岁都市白领，在文案中更突出零糖解腻和下午茶提神场景"
        rep_resp = client.post(f"/tasks/{task_id}/reply", json={"answer": reply_prompt, "files": []})
        assert rep_resp.status_code == 200
        task_v2 = asyncio.run(_run_orchestrator_task(task_id, reply_prompt, is_revision=True))
        assert task_v2["status"] == "done" and int(task_v2["version"]) == 2
        v2_design = task_v2["design"]
        assert len(v2_design.get("team_trace", [])) == 3
        v2_zip = Path(task_v2["output_file"])
        v2_report = Path(v2_design["report_file"])
        assert v2_zip.exists() and v2_report.exists()
        print(f"[3/3] team_brand_marketing_kit reply v2 PASSED: zip={v2_zip}, report={v2_report}")

        print(
            json.dumps(
                {
                    "task_id": task_id,
                    "v1_zip": str(zip_path),
                    "v1_report": str(report_path),
                    "v2_zip": str(v2_zip),
                    "v2_report": str(v2_report),
                    "v2_pngs": v2_design["output_files"]["pngs"],
                    "team_trace": v2_design["team_trace"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    run_all_tests()
