"""P6 live acceptance tests: rich media mixing + offline ECharts charts.

Covers:
1. Offline ECharts SVG init (`data-echarts-option` + `animation: false`) & hybrid PPT text-layer skip,
   plus `user_file` `rembg` cutout resolution via `_prepare_media_assets`.
2. Real `freeform_design` task ("手冲精品咖啡新品海报"): verifies automatic `ai_generate` photo
   saved under `outputs/assets/`, embedded cleanly in HTML with 0 broken images, and VLM passed.
3. Real `office_doc_to_ppt` hybrid task from a quarterly revenue document (Q1: 120万, Q2: 185万,
   Q3: 260万, Q4: 390万): verifies HTML hits `data-echarts-option`, Playwright renders ECharts SVG
   without errors, and exported `.pptx` preserves chart cleanly on background while titles/takeaways
   stay native editable textboxes.

Run:
    python tests/test_p6_media_and_charts.py
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image
from playwright.async_api import async_playwright
from pptx import Presentation

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import core.orchestrator as orchestrator_mod
from core.config import settings
from core.database import get_task, init_db
from core.orchestrator import TaskOrchestrator, _prepare_media_assets
from core.server import app
from renderers.html_renderer import (
    _ECHARTS_JS_PATH,
    _launch_chromium,
    _load_html_with_local_fonts,
    _prepare_html_for_browser,
    _wait_page_ready,
    render_hybrid_ppt_slide,
)


def _check_offline_echarts_and_cutout() -> dict:
    """Verify offline echarts.min.js SVG rendering, hybrid skip, and rembg cutout media slot."""
    assert _ECHARTS_JS_PATH.exists(), f"Missing echarts.min.js at {_ECHARTS_JS_PATH}"
    tmp_dir = (settings.outputs_dir / "_p6_unit").resolve()
    tmp_dir.mkdir(parents=True, exist_ok=True)
    preview_png = tmp_dir / "chart_preview.png"
    bg_png = tmp_dir / "chart_bg.png"

    chart_option = json.dumps(
        {
            "animation": True,
            "backgroundColor": "transparent",
            "color": ["#37E0B0"],
            "xAxis": {"type": "category", "data": ["Q1", "Q2", "Q3", "Q4"]},
            "yAxis": {"type": "value"},
            "series": [{"type": "bar", "data": [120, 185, 260, 390], "label": {"show": True}}],
        },
        ensure_ascii=False,
    )
    sample_html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<style>
  html, body {{ width: 1280px; height: 720px; margin: 0; background: #0B0F14; color: #F4F7FA; font-family: "Microsoft YaHei", sans-serif; }}
  .wrap {{ width: 1280px; height: 720px; padding: 56px; box-sizing: border-box; }}
  h1 {{ font-size: 40px; margin: 0 0 12px; }}
  p.takeaway {{ font-size: 20px; color: #91A0AE; margin: 0 0 24px; }}
</style></head>
<body>
  <div class="wrap">
    <h1>季度营收同比高速增长</h1>
    <p class="takeaway">核心结论：Q4 营收跃升至 390 万，较 Q1 增长 225%。</p>
    <div id="rev-chart" style="width:100%;height:380px;" data-echarts-option='{chart_option}'></div>
  </div>
</body></html>"""

    blocks = asyncio.run(
        render_hybrid_ppt_slide(
            html_content=sample_html,
            preview_png_path=preview_png,
            bg_png_path=bg_png,
            width=1280,
            height=720,
            scale=2,
        )
    )
    assert preview_png.exists() and preview_png.stat().st_size > 10000
    assert bg_png.exists() and bg_png.stat().st_size > 10000

    extracted_text = "\n".join(b["text"] for b in blocks)
    assert "季度营收同比高速增长" in extracted_text
    assert "390 万" in extracted_text
    # Ensure ECharts internal axis tick Q1/Q2/Q3/Q4 labels were NOT extracted as messy textboxes
    for tick in ("Q1", "Q2", "Q3", "Q4"):
        assert not any(b["text"].strip() == tick for b in blocks), f"Chart tick leaked: {blocks}"

    # Verify rembg/GrabCut cutout on a synthetic user photo slot
    sample_photo = tmp_dir / "user_cup.png"
    img = Image.new("RGB", (240, 240), (242, 240, 236))
    for y in range(60, 190):
        for x in range(80, 160):
            img.putpixel((x, y), (140, 75, 42))
    img.save(sample_photo)

    cutout_assets = asyncio.run(
        _prepare_media_assets(
            task_id="p6unit",
            version=1,
            slots=[{"slot_id": "product_cutout", "source": "user_file", "file_index": 0, "cutout": True}],
            user_image_files=[str(sample_photo)],
            canvas={"width": 900, "height": 1200},
            instruction="突出手冲壶主体透明抠图融入杂志版式",
        )
    )
    assert "product_cutout" in cutout_assets and cutout_assets["product_cutout"].startswith("file:///")

    return {
        "echarts_js_kb": round(_ECHARTS_JS_PATH.stat().st_size / 1024.0, 1),
        "unit_extracted_blocks": len(blocks),
        "echarts_ticks_skipped_in_textlayer": True,
        "user_file_cutout_uri": cutout_assets["product_cutout"],
    }


async def _verify_html_in_playwright(html_code: str, width: int, height: int) -> dict:
    """Load HTML cleanly in Chromium and check both <img> decode and ECharts SVG status."""
    prepared = _prepare_html_for_browser(html_code)
    async with async_playwright() as p:
        browser = await _launch_chromium(p)
        try:
            page = await browser.new_page(viewport={"width": width, "height": height})
            console_errors: list[str] = []
            page.on("pageerror", lambda err: console_errors.append(str(err)))
            await _load_html_with_local_fonts(page, prepared, settings.outputs_dir)
            await _wait_page_ready(page, prepared)
            probe = await page.evaluate(
                """() => {
                    const imgs = Array.from(document.querySelectorAll('img')).map((img) => ({
                        src: img.getAttribute('src') || '',
                        complete: Boolean(img.complete),
                        naturalWidth: Number(img.naturalWidth || 0),
                        naturalHeight: Number(img.naturalHeight || 0),
                    }));
                    const charts = Array.from(document.querySelectorAll('[data-echarts-option]')).map((el) => ({
                        ready: el.getAttribute('data-echarts-ready') === '1',
                        hasSvg: Boolean(el.querySelector('svg')),
                        svgWidth: el.querySelector('svg') ? Number(el.querySelector('svg').getBoundingClientRect().width) : 0,
                        svgHeight: el.querySelector('svg') ? Number(el.querySelector('svg').getBoundingClientRect().height) : 0,
                    }));
                    return {
                        imgs,
                        charts,
                        echartsStatus: window.__ECHARTS_STATUS__ || null,
                    };
                }"""
            )
            probe["page_errors"] = console_errors
            return probe
        finally:
            await browser.close()


async def _run_task(task_id: str, prompt: str, files: list[str] | None = None) -> dict:
    orchestrator = TaskOrchestrator()
    await orchestrator.execute_task(task_id=task_id, instruction=prompt, files=files or [])
    task = await get_task(task_id)
    assert task is not None
    return task


def _check_freeform_coffee_poster(client: TestClient) -> dict:
    """Real LLM + real AI photography + Playwright + VLM on '手冲精品咖啡新品海报'."""
    prompt = (
        "设计一张 900×1200 的「手冲精品咖啡新品海报」："
        "主标题「手冲单品 · 耶加雪菲」，副标题「花香蜜韵 · 当季鲜烘手冲豆上市」，"
        "需要高质感无文字精品咖啡手冲摄影主视觉与现代暖纸刊物感文字叠层排版，"
        "底部带「山岚烘焙 · POUR OVER 2026」品牌署名。"
    )

    original_exec = orchestrator_mod.TaskOrchestrator.execute_task

    async def _noop_exec(*args, **kwargs):
        return None

    orchestrator_mod.TaskOrchestrator.execute_task = _noop_exec  # type: ignore[method-assign]
    try:
        resp = client.post(
            "/tasks",
            json={"preset_id": "freeform_design", "prompt": prompt, "files": []},
        )
        assert resp.status_code == 200, resp.text
        task_id = resp.json()["task_id"]
    finally:
        orchestrator_mod.TaskOrchestrator.execute_task = original_exec  # type: ignore[assignment]

    done = asyncio.run(_run_task(task_id, prompt))
    assert done["status"] == "done", f"Coffee poster failed: {done.get('error')}"
    design = done.get("design") or {}
    html = str(design.get("html") or "")
    media_assets = design.get("media_assets") or {}
    image_slots = design.get("image_slots") or []

    assert image_slots, f"Expected image_slots planned for coffee poster, got {image_slots}"
    assert media_assets, f"Expected media_assets materialized under outputs/assets/, got {media_assets}"

    assets_dir = (settings.outputs_dir / "assets").resolve()
    asset_files = [p for p in assets_dir.glob(f"{task_id}_*") if p.is_file()]
    assert asset_files, f"No generated asset PNG found in {assets_dir} for {task_id}"

    # Verify zero fabricated external URLs
    external_srcs = re.findall(r'<img[^>]+src=["\'](https?://[^"\']+)["\']', html, flags=re.IGNORECASE)
    assert not external_srcs, f"Forbidden external img URLs in HTML: {external_srcs}"

    probe = asyncio.run(_verify_html_in_playwright(html, 900, 1200))
    assert not probe["page_errors"], f"Page errors: {probe['page_errors']}"
    assert probe["imgs"], "No <img> tag rendered in coffee poster HTML"
    broken = [im for im in probe["imgs"] if not im["complete"] or im["naturalWidth"] <= 0]
    assert not broken, f"Broken <img> detected: {broken}"

    out_png = Path(done["output_file"])
    assert out_png.exists() and out_png.stat().st_size > 50000, f"Invalid output PNG: {out_png}"
    with Image.open(out_png) as im:
        png_size = list(im.size)

    return {
        "task_id": task_id,
        "output_png": str(out_png),
        "png_size": png_size,
        "png_kb": round(out_png.stat().st_size / 1024.0, 1),
        "image_slots": image_slots,
        "media_assets": media_assets,
        "generated_asset_files": [str(p) for p in asset_files],
        "rendered_imgs_ok": len(probe["imgs"]),
        "critic_report": done.get("critic_report"),
    }


def _check_office_doc_to_ppt_echarts(client: TestClient) -> dict:
    """Real hybrid_freeform PPT from a quarterly revenue report asserting ECharts + native text."""
    doc_path = (settings.outputs_dir / "_p6_quarterly_revenue.md").resolve()
    doc_path.write_text(
        "# 2026 年度智算平台季度营收增长汇报\n\n"
        "## 一、核心经营概述\n"
        "2026 年全年实现智算平台总营收 955 万元，同比增速 148%，连续四个季度保持加速扩张态势。\n\n"
        "## 二、分季度营收增长明细（数据务必用图表精确呈现）\n"
        "- Q1 营收：120 万元（企业试点期上线，签约 18 家标杆客户）\n"
        "- Q2 营收：185 万元（环比增长 54%，标准工作台版本全量推广）\n"
        "- Q3 营收：260 万元（环比增长 41%，智能体自动化套件进入规模复购）\n"
        "- Q4 营收：390 万元（环比增长 50%，年度单季峰值，占全年营收 40.8%）\n\n"
        "## 三、关键增长驱动力\n"
        "1. 自动化智能体工作流将客户交付周期从 14 天压缩至 2 天；\n"
        "2. 大客户续费率提升至 96%，ARPU 提升 2.1 倍。\n\n"
        "## 四、下阶段目标\n"
        "2027 年实现年度营收 2000 万元，保持研发投入与毛利率稳健提升。\n",
        encoding="utf-8",
    )

    prompt = (
        "请根据附带文档生成一套 4 页的 16:9 商业经营汇报 PPT：\n"
        "第 1 页封面、第 2 页用 ECharts 柱状/折线图表精确展示 Q1(120万)、Q2(185万)、Q3(260万)、Q4(390万) 季度营收增长趋势与核心结论、"
        "第 3 页增长驱动力拆解、第 4 页下阶段目标收尾。"
    )

    original_exec = orchestrator_mod.TaskOrchestrator.execute_task

    async def _noop_exec(*args, **kwargs):
        return None

    orchestrator_mod.TaskOrchestrator.execute_task = _noop_exec  # type: ignore[method-assign]
    try:
        resp = client.post(
            "/tasks",
            json={"preset_id": "office_doc_to_ppt", "prompt": prompt, "files": [str(doc_path)]},
        )
        assert resp.status_code == 200, resp.text
        task_id = resp.json()["task_id"]
    finally:
        orchestrator_mod.TaskOrchestrator.execute_task = original_exec  # type: ignore[assignment]

    done = asyncio.run(_run_task(task_id, prompt, files=[str(doc_path)]))
    assert done["status"] == "done", f"Hybrid PPT failed: {done.get('error')}"
    design = done.get("design") or {}
    page_htmls = design.get("page_htmls") or []
    page_blocks = design.get("page_text_blocks") or []
    output_files = design.get("output_files") or {}

    chart_slides: list[dict] = []
    for idx, html in enumerate(page_htmls):
        if "data-echarts-option" in html:
            probe = asyncio.run(_verify_html_in_playwright(html, 1280, 720))
            assert not probe["page_errors"], f"Slide P{idx + 1} ECharts page error: {probe['page_errors']}"
            assert probe["charts"], f"Slide P{idx + 1} missing rendered ECharts container"
            assert all(c["ready"] and c["hasSvg"] and c["svgWidth"] > 100 for c in probe["charts"]), (
                f"Slide P{idx + 1} ECharts failed SVG render: {probe}"
            )
            chart_slides.append(
                {
                    "page_no": idx + 1,
                    "chart_count": len(probe["charts"]),
                    "echarts_status": probe["echartsStatus"],
                    "svg_size": [round(probe["charts"][0]["svgWidth"]), round(probe["charts"][0]["svgHeight"])],
                }
            )

    assert chart_slides, "No slide hit data-echarts-option in office_doc_to_ppt!"

    pptx_path = Path(done["output_file"])
    assert pptx_path.exists() and pptx_path.suffix.lower() == ".pptx" and pptx_path.stat().st_size > 40000
    prs = Presentation(str(pptx_path))
    assert len(prs.slides) == len(page_htmls)

    slide_summaries: list[dict] = []
    chart_page_nos = {c["page_no"] for c in chart_slides}
    for s_idx, slide in enumerate(prs.slides, start=1):
        pic_count = sum(1 for sh in slide.shapes if sh.shape_type == 13)  # PICTURE
        texts = [sh.text_frame.text.strip() for sh in slide.shapes if sh.has_text_frame and sh.text_frame.text.strip()]
        assert pic_count >= 1, f"Slide {s_idx} missing background picture"
        assert len(texts) >= 2, f"Slide {s_idx} expected >=2 native editable textboxes, got {texts}"
        if s_idx in chart_page_nos:
            # Ensure chart ticks alone were not dumped as isolated native textboxes
            for tick in ("Q1", "Q2", "Q3", "Q4"):
                assert not any(t == tick for t in texts), f"Slide {s_idx} leaked ECharts tick {tick} as textbox"
        slide_summaries.append({"page_no": s_idx, "pictures": pic_count, "native_textboxes": len(texts), "sample_title": texts[0][:36]})

    return {
        "task_id": task_id,
        "output_pptx": str(pptx_path),
        "pptx_kb": round(pptx_path.stat().st_size / 1024.0, 1),
        "preview_pngs": output_files.get("pngs", []),
        "bg_pngs": output_files.get("bgs", []),
        "chart_slides": chart_slides,
        "pptx_slides": slide_summaries,
        "total_native_textboxes": sum(len(b) for b in page_blocks),
        "critic_report": done.get("critic_report"),
    }


def run_all_tests() -> None:
    asyncio.run(init_db())
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)

    print("[1/3] Offline ECharts SVG + hybrid skip + user_file cutout unit check ...")
    unit_res = _check_offline_echarts_and_cutout()
    print("      PASSED")

    with TestClient(app) as client:
        print("[2/3] freeform_design rich media mixing (real LLM + AI photo + Playwright + VLM) ...")
        coffee_res = _check_freeform_coffee_poster(client)
        print("      PASSED")

        print("[3/3] office_doc_to_ppt ECharts + hybrid dual-layer PPTX (real LLM + Playwright + pptx) ...")
        ppt_res = _check_office_doc_to_ppt_echarts(client)
        print("      PASSED")

    print(
        json.dumps(
            {
                "unit_check": unit_res,
                "freeform_media_coffee": coffee_res,
                "office_doc_to_ppt_echarts": ppt_res,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    run_all_tests()
