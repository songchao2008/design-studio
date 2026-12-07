"""P2 hybrid acceptance test: 16:9 hybrid freeform deck = text-free background + native text."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from pptx import Presentation

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.config import settings
from core.database import get_task, init_db

SOURCE_DOC = ROOT_DIR / "outputs" / "test_ppt_source.md"
KEYWORDS = ("320", "78", "98.6", "数据接入层", "智能体", "编排")


def _ensure_source_doc() -> Path:
    assert SOURCE_DOC.exists(), f"缺少测试文档: {SOURCE_DOC}"
    return SOURCE_DOC


def main() -> None:
    asyncio.run(init_db())
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)
    source_doc = _ensure_source_doc()

    from fastapi.testclient import TestClient

    from core import server as server_mod
    from core.server import app

    async def _noop_exec(*args, **kwargs):  # noqa: ANN002, ANN003
        return None

    server_mod.orchestrator.execute_task = _noop_exec  # type: ignore[method-assign]

    prompt = (
        "请根据附件文档生成一份 5 页的发布会级商业汇报 PPT（16:9），"
        "面向企业管理层，包含封面、痛点与方案对比、核心数据、实施路线图、总结行动号召，"
        "每页版式必须截然不同。"
    )

    with TestClient(app) as client:
        create_resp = client.post(
            "/tasks",
            json={"preset_id": "office_doc_to_ppt", "prompt": prompt, "files": [str(source_doc)]},
        )
        assert create_resp.status_code == 200, create_resp.text
        task_id = create_resp.json()["task_id"]

    from core.orchestrator import PresetRegistry, TaskOrchestrator

    preset = PresetRegistry().get_preset("office_doc_to_ppt")
    assert preset is not None
    assert str(preset.get("render_mode")) == "hybrid_freeform", "预设未切换到 hybrid_freeform"
    assert int((preset.get("canvas") or {}).get("width", 0)) == 1280
    assert int((preset.get("canvas") or {}).get("height", 0)) == 720

    orchestrator = TaskOrchestrator()
    asyncio.run(
        orchestrator.execute_task(
            task_id,
            prompt,
            files=[str(source_doc)],
            is_revision=False,
        )
    )

    task = asyncio.run(get_task(task_id))
    assert task is not None
    assert task.get("status") == "done", f"任务失败: {task.get('status')} / {task.get('error')}"

    design = task.get("design") or {}
    pages = design.get("pages") or []
    output_files = design.get("output_files") or {}
    pptx_path = Path(str(output_files.get("pptx") or ""))
    assert pptx_path.exists(), f"未生成 .pptx: {pptx_path}"

    # ---- 1. 5 slides, 16:9 ----
    prs = Presentation(str(pptx_path))
    slides = list(prs.slides)
    assert len(slides) == 5, f"期望 5 页，实际 {len(slides)} 页"
    ratio = prs.slide_width / prs.slide_height
    assert abs(ratio - 16 / 9) < 0.01, f"非 16:9: {ratio:.3f}"
    assert len(pages) == 5, f"策划页数异常: {len(pages)}"

    # ---- 2. each slide = 1 full-bleed text-free bg + >=2 native text frames ----
    all_text: list[str] = []
    per_page_counts: list[int] = []
    for idx, slide in enumerate(slides, start=1):
        pictures = [sh for sh in slide.shapes if sh.shape_type == 13]
        assert len(pictures) == 1, f"第 {idx} 页应含 1 张全屏底图，实际 {len(pictures)}"
        pic = pictures[0]
        assert pic.left == 0 and pic.top == 0, f"第 {idx} 页底图未全铺"
        assert abs(pic.width - prs.slide_width) < 20000, f"第 {idx} 页底图宽度异常"
        assert abs(pic.height - prs.slide_height) < 20000, f"第 {idx} 页底图高度异常"

        frames = [
            sh for sh in slide.shapes
            if sh.has_text_frame and sh.text_frame.text.strip()
        ]
        assert len(frames) >= 2, f"第 {idx} 页原生可编辑文本框过少: {len(frames)}"
        per_page_counts.append(len(frames))
        all_text.extend(sh.text_frame.text for sh in frames)

    deck_text = "\n".join(all_text)
    hits = [kw for kw in KEYWORDS if kw in deck_text]
    assert len(hits) >= 2, f"未提取到文档核心关键词，命中: {hits}\n{deck_text[:600]}"

    # ---- 3. previews + text-free backgrounds all exist ----
    pngs = output_files.get("pngs") or []
    bgs = output_files.get("bgs") or []
    assert len(pngs) == 5, f"预览 PNG 数量异常: {len(pngs)}"
    assert len(bgs) == 5, f"无字底图数量异常: {len(bgs)}"
    for path_str in [*pngs, *bgs]:
        path = Path(path_str)
        assert path.exists() and path.stat().st_size > 10_000, f"图片异常: {path_str}"

    series_dna = design.get("series_dna") or {}
    print("=" * 72)
    print("P2 HYBRID PPT ACCEPTANCE PASSED")
    print(f"pptx       : {pptx_path}")
    print(f"slides     : {len(slides)}  ({prs.slide_width} x {prs.slide_height} EMU)")
    print(f"visual DNA : {series_dna.get('style_name', '—')}")
    print(f"palette    : {series_dna.get('palette', {})}")
    for i, page in enumerate(pages, start=1):
        print(f"  P{i}: {page.get('layout_archetype', '')} | title={page.get('title', '')} | textframes={per_page_counts[i - 1]}")
    print(f"keyword hits: {hits}")
    print(f"previews   : {len(pngs)} -> {pngs[0]}")
    print(f"backgrounds: {len(bgs)} -> {bgs[0]}")
    print("=" * 72)


if __name__ == "__main__":
    main()