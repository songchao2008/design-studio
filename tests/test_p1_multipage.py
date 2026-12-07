"""End-to-end automated acceptance tests for P1 Multi-Page Suite, Doc Parser & Editable PPTX."""

from __future__ import annotations

import asyncio
import json
import sys
import zipfile
from pathlib import Path

from docx import Document
from fastapi.testclient import TestClient
from pptx import Presentation

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.config import settings
from core.database import get_task, init_db
from core.doc_parser import extract_text_from_file
from core.orchestrator import TaskOrchestrator
from core.server import app


def _create_sample_docx(target_path: Path) -> Path:
    """Create a temporary Chinese business report .docx with headings, paragraphs, and a metrics table."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    doc.add_heading("2026 智能设计中台年度效率复盘报告", level=1)
    doc.add_paragraph(
        "本报告全面复盘 Design Studio Engine 在自媒体运营、电商主图生产与商业汇报场景中的落地效果。"
        "通过将大模型结构化策划与确定性浏览器渲染、原子修图引擎相结合，团队实现了设计产能的跨越式升级。"
    )
    doc.add_heading("一、核心业务痛点与改造方案", level=2)
    doc.add_paragraph("1. 传统人工排版耗时久：单套小红书图文或汇报 PPT 平均耗时 2.5 小时，返工率高。")
    doc.add_paragraph("2. 多格式交付割裂：策划文案与视觉成图分离，缺少一键生成 PDF、ZIP 与可编辑 PPTX 的闭环。")
    doc.add_paragraph("3. 解决策略：引入 multi_page 多页编排引擎与 VLM 首页自愈质检，实现文档直出成套物料。")

    doc.add_heading("二、Q4 实测核心指标对比", level=2)
    table = doc.add_table(rows=4, cols=3)
    headers = ["核心指标", "上线后表现", "同比改善说明"]
    for idx, text in enumerate(headers):
        table.rows[0].cells[idx].text = text
    rows_data = [
        ("单套内容产出效率", "4.2x", "端到端平均交付耗时压缩至 45 秒内"),
        ("文字零乱码准确率", "100%", "HTML/CSS 与原生 PPT 文本框双重可控"),
        ("商业团队满意度", "96.8%", "覆盖 13 类高频商业视觉场景"),
    ]
    for r_idx, row_vals in enumerate(rows_data, start=1):
        for c_idx, val in enumerate(row_vals):
            table.rows[r_idx].cells[c_idx].text = val

    doc.add_heading("三、下阶段推广计划", level=2)
    doc.add_paragraph("建议下季度将产品发布会汇报、月度经营分析全面接入文档转 PPT 流水线，释放 70% 重复排版人力。")
    doc.save(str(target_path))
    return target_path


async def _run_orchestrator_task(task_id: str, instruction: str, files: list[str] | None = None, is_revision: bool = False) -> dict:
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

    # Disable FastAPI background task spawning during HTTP create/reply so orchestrator runs deterministically once
    from core import server as server_mod

    async def _noop_exec(*args, **kwargs):
        return None

    server_mod.orchestrator.execute_task = _noop_exec  # type: ignore[method-assign]

    with TestClient(app) as client:
        # 1. Verify /presets returns all 13 presets including multi_page ones
        resp = client.get("/presets")
        assert resp.status_code == 200, f"GET /presets failed: {resp.text}"
        presets = resp.json()["presets"]
        preset_ids = {p["id"] for p in presets}
        print(f"[1/4] /presets count = {len(presets)}, ids = {sorted(preset_ids)}")
        assert len(presets) >= 13, f"Expected >= 13 presets, got {len(presets)}"
        assert "social_carousel_suite" in preset_ids
        assert "office_doc_to_ppt" in preset_ids

        # 2. Verify doc_parser extracts .docx text & table cleanly
        sample_docx = _create_sample_docx(settings.outputs_dir / "test_p1_source_doc.docx")
        extracted = extract_text_from_file(sample_docx)
        assert "2026 智能设计中台年度效率复盘报告" in extracted
        assert "4.2x" in extracted
        assert "96.8%" in extracted
        print(f"[2/4] doc_parser extracted {len(extracted)} chars from .docx cleanly")

        # 3. End-to-end test: social_carousel_suite (4 pages -> 4 PNGs + PDF + ZIP + reply v2)
        carousel_prompt = "制作一套 4 页的『AI 时代职场人必备 3 个自动化思维』小红书干货套图"
        create_carousel = client.post(
            "/tasks",
            json={"preset_id": "social_carousel_suite", "prompt": carousel_prompt, "files": []},
        )
        assert create_carousel.status_code == 200, create_carousel.text
        c_task_id = create_carousel.json()["task_id"]

        c_task = asyncio.run(_run_orchestrator_task(c_task_id, carousel_prompt))
        assert c_task["status"] == "done", f"Carousel task failed: {c_task.get('error')}"
        c_design = c_task["design"]
        c_outputs = c_design.get("output_files", {})
        c_pngs = [Path(p) for p in c_outputs.get("pngs", [])]
        c_pdf = Path(c_outputs["pdf"])
        c_zip = Path(c_outputs["zip"])
        assert len(c_pngs) == 4, f"Expected 4 PNG pages, got {len(c_pngs)}"
        for png in c_pngs:
            assert png.exists() and png.stat().st_size > 10000, f"Invalid PNG: {png}"
        assert c_pdf.exists() and c_pdf.stat().st_size > 10000
        assert c_zip.exists() and c_zip.stat().st_size > 10000

        with zipfile.ZipFile(c_zip, "r") as zf:
            names = zf.namelist()
            assert len(names) >= 5, f"Expected 4 PNGs + 1 PDF in ZIP, got {names}"

        dl_zip = client.get(f"/tasks/{c_task_id}/download")
        assert dl_zip.status_code == 200
        assert "zip" in dl_zip.headers.get("content-type", "").lower()
        print(f"[3/4] social_carousel_suite PASSED: zip={c_zip}, pdf={c_pdf}, pngs={len(c_pngs)}")

        # Quick reply test for multi_page
        reply_instr = "把第 1 页主标题改为『AI 自动化 3 大核心思维』"
        rep_resp = client.post(f"/tasks/{c_task_id}/reply", json={"answer": reply_instr, "files": []})
        assert rep_resp.status_code == 200
        c_task_v2 = asyncio.run(_run_orchestrator_task(c_task_id, reply_instr, is_revision=True))
        assert c_task_v2["status"] == "done" and int(c_task_v2["version"]) == 2
        print(f"[3b/4] social_carousel_suite reply v2 PASSED: output={c_task_v2['output_file']}")

        # 4. End-to-end test: office_doc_to_ppt (.docx -> PNG previews + native editable .pptx)
        ppt_prompt = "请根据这份年度效率复盘文档，提炼制作一套 4 页商业汇报 PPT"
        create_ppt = client.post(
            "/tasks",
            json={"preset_id": "office_doc_to_ppt", "prompt": ppt_prompt, "files": [str(sample_docx)]},
        )
        assert create_ppt.status_code == 200, create_ppt.text
        p_task_id = create_ppt.json()["task_id"]

        p_task = asyncio.run(_run_orchestrator_task(p_task_id, ppt_prompt, files=[str(sample_docx)]))
        assert p_task["status"] == "done", f"Doc-to-PPT task failed: {p_task.get('error')}"
        p_design = p_task["design"]
        p_outputs = p_design.get("output_files", {})
        p_pngs = [Path(p) for p in p_outputs.get("pngs", [])]
        p_pptx = Path(p_task["output_file"])
        assert p_pptx.suffix.lower() == ".pptx" and p_pptx.exists()
        assert len(p_pngs) >= 4, f"Expected >= 4 slide PNG previews, got {len(p_pngs)}"

        prs = Presentation(str(p_pptx))
        assert len(prs.slides) >= 4, f"Expected >= 4 slides in PPTX, got {len(prs.slides)}"
        non_empty_text_slides = 0
        for slide in prs.slides:
            texts = [
                sh.text_frame.text.strip()
                for sh in slide.shapes
                if getattr(sh, "has_text_frame", False) and sh.has_text_frame and sh.text_frame.text.strip()
            ]
            if texts:
                non_empty_text_slides += 1
        assert non_empty_text_slides >= 4, "Expected native editable non-empty textboxes across slides"

        dl_pptx = client.get(f"/tasks/{p_task_id}/download")
        assert dl_pptx.status_code == 200
        assert "presentationml" in dl_pptx.headers.get("content-type", "").lower()

        print(f"[4/4] office_doc_to_ppt PASSED: pptx={p_pptx}, slides={len(prs.slides)}, pngs={len(p_pngs)}")
        print(
            json.dumps(
                {
                    "carousel_zip": str(c_task_v2["output_file"]),
                    "carousel_preview_p1": str(c_task_v2["design"]["output_files"]["pngs"][0]),
                    "ppt_file": str(p_pptx),
                    "ppt_preview_p1": str(p_pngs[0]),
                    "ppt_preview_p3": str(p_pngs[2]),
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    run_all_tests()
