"""P5 live acceptance tests: local commercial fonts + Brand Kit end-to-end.

Covers:
1. font_manager scanning, @font-face generation and graceful empty fallback.
2. Renderer injection of local @font-face into freeform HTML.
3. GET/POST /brand-kits and brand prompt / logo data URI.
4. brand_kit_id passed through POST /tasks -> orchestrator -> freeform_design,
   asserting the real generated HTML contains the brand HEX palette and footer
   signature, and that series_dna is brand-locked.
5. POST /consult accepts brand_kit_id and injects the brand spec into the Brief.

Run:
    python tests/test_p5_brand_and_fonts.py
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import core.consultant as consultant_mod
import core.orchestrator as orchestrator_mod
import renderers.font_manager as font_manager
from core.brand_kit import BRAND_KITS_DIR, apply_brand_to_series_dna, format_brand_kit_prompt
from core.config import settings
from core.database import get_task, init_db
from core.orchestrator import TaskOrchestrator
from core.server import app
from renderers.html_renderer import _inject_local_fonts


def _check_font_manager() -> dict:
    """Test scanning, @font-face output, renderer injection, and empty fallback."""
    font_dir = font_manager.FONT_DIR
    font_dir.mkdir(parents=True, exist_ok=True)
    dummy = font_dir / "P5TestFont-Regular.ttf"
    dummy.write_bytes(b"\x00\x01\x00\x00p5-test-font")

    try:
        fonts = font_manager.get_available_fonts()
        names = {item["name"] for item in fonts}
        assert "P5TestFont" in names, f"dummy font not scanned: {names}"
        dummy_entry = next(item for item in fonts if item["name"] == "P5TestFont")
        assert dummy_entry["style_tag"], "Missing style tag"
        assert dummy_entry["files"], "Missing font file list"

        css = font_manager.build_font_face_css()
        assert "@font-face" in css and 'font-family: "P5TestFont"' in css
        assert "file:///" in css, "font src must be an absolute file:/// URI"
        assert "format(\"truetype\")" in css

        probe = "<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>x</body></html>"
        injected = _inject_local_fonts(probe)
        assert 'id="local-commercial-fonts"' in injected
        assert "@font-face" in injected and "P5TestFont" in injected
        # Idempotent
        assert _inject_local_fonts(injected).count('id="local-commercial-fonts"') == 1

        catalog = font_manager.get_font_prompt_catalog()
        assert "P5TestFont" in catalog
    finally:
        dummy.unlink(missing_ok=True)

    # Real Chromium must actually load the local @font-face files (file:// origin).
    chromium_fonts = _check_chromium_font_loading()

    # Graceful fallback: point FONT_DIR at an empty temp dir.
    empty_dir = Path(tempfile.mkdtemp(prefix="p5_fonts_empty_"))
    original_dir = font_manager.FONT_DIR
    try:
        font_manager.FONT_DIR = empty_dir.resolve()
        assert font_manager.get_available_fonts() == []
        assert font_manager.build_font_face_css() == ""
        fallback_catalog = font_manager.get_font_prompt_catalog()
        assert "PingFang SC" in fallback_catalog and "为空" in fallback_catalog
    finally:
        font_manager.FONT_DIR = original_dir
        shutil.rmtree(empty_dir, ignore_errors=True)

    return {
        "dummy_family_detected": "P5TestFont",
        "font_face_css_ok": True,
        "renderer_injection_ok": True,
        "chromium_fonts_loaded": chromium_fonts,
        "empty_fallback_ok": True,
        "available_fonts": [item["name"] for item in font_manager.get_available_fonts()],
    }


def _check_chromium_font_loading() -> dict:
    """Assert Chromium really loads every scanned local font from file:///."""
    fonts = [item["name"] for item in font_manager.get_available_fonts()]
    if not fonts:
        return {"skipped": "no local fonts installed"}

    from playwright.async_api import async_playwright

    from renderers.html_renderer import _launch_chromium, _load_html_with_local_fonts

    css = font_manager.build_font_face_css()
    body = "".join(
        f'<div style="font-family:{name}">{name} 字体 Aa 123</div>' for name in fonts
    )
    html = (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        f"{css}</head><body>{body}</body></html>"
    )

    async def _probe() -> dict:
        async with async_playwright() as p:
            browser = await _launch_chromium(p)
            try:
                page = await browser.new_page(viewport={"width": 800, "height": 600})
                await _load_html_with_local_fonts(page, html, settings.outputs_dir)
                for name in fonts:
                    await page.evaluate(f"document.fonts.load('16px {name}')")
                await page.evaluate("document.fonts.ready")
                return await page.evaluate(
                    "(names) => { const r = {}; for (const n of names) "
                    "r[n] = document.fonts.check('16px ' + n); return r; }",
                    fonts,
                )
            finally:
                await browser.close()

    status = asyncio.run(_probe())
    missing = [name for name in fonts if not status.get(name)]
    assert not missing, f"Chromium failed to load local fonts: {missing}"
    return status


def _check_brand_kit_api(client: TestClient) -> dict:
    """Test built-in brand kit listing, prompt formatting, logo URI, and POST save."""
    resp = client.get("/brand-kits")
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    ids = {kit["id"] for kit in payload["brand_kits"]}
    assert {"demo_coffee", "demo_tech_studio"} <= ids, f"missing builtin kits: {ids}"

    coffee = next(kit for kit in payload["brand_kits"] if kit["id"] == "demo_coffee")
    assert coffee["colors"]["primary"] == "#A45A32"
    assert coffee["has_logo"] is True

    prompt, logo_uri = format_brand_kit_prompt("demo_coffee")
    assert "#A45A32" in prompt and "#F6F1E7" in prompt and "#D97706" in prompt
    assert "山岚咖啡 · SHANLAN COFFEE" in prompt
    assert logo_uri and logo_uri.startswith("data:image/svg+xml;base64,")

    temp_id = "p5_temp_brand"
    temp_path = BRAND_KITS_DIR / f"{temp_id}.yaml"
    temp_path.unlink(missing_ok=True)
    create_body = {
        "id": temp_id,
        "name": "P5 临时品牌",
        "industry": "测试",
        "colors": {
            "primary": "#123456",
            "secondary": "#E5E7EB",
            "background": "#FAFAFA",
            "text": "#111111",
            "accent": "#FF8800",
        },
        "fonts": {"heading": "SmileySans", "body": "SourceHanSansSC"},
        "tone_of_voice": {"style": "简洁", "banned_words": ["最"]},
        "footer_signature": "P5 TEMP STUDIO",
    }
    try:
        post_resp = client.post("/brand-kits", json=create_body)
        assert post_resp.status_code == 200, post_resp.text
        assert post_resp.json()["brand_kit"]["id"] == temp_id
        assert temp_path.exists(), "POST /brand-kits did not write YAML"

        refreshed = client.get("/brand-kits").json()["brand_kits"]
        assert temp_id in {kit["id"] for kit in refreshed}
    finally:
        temp_path.unlink(missing_ok=True)

    # Deterministic series_dna brand lock.
    dna = apply_brand_to_series_dna(
        {"palette": {"accent_hex": "#000000", "background_hex": "#FFFFFF"}},
        coffee,
    )
    assert dna["palette"]["accent_hex"] == "#D97706"
    assert dna["palette"]["background_hex"] == "#F6F1E7"
    assert dna["brand_kit_id"] == "demo_coffee"
    assert "SHANLAN COFFEE" in dna["footer_spec"]

    return {
        "builtin_ids": sorted(ids),
        "prompt_contains_palette_and_signature": True,
        "logo_data_uri_prefix": logo_uri[:32],
        "post_roundtrip_ok": True,
        "series_dna_lock_ok": True,
    }


async def _run_task(task_id: str, prompt: str) -> dict:
    orchestrator = TaskOrchestrator()
    await orchestrator.execute_task(task_id=task_id, instruction=prompt, files=[])
    task = await get_task(task_id)
    assert task is not None
    return task


def _check_freeform_with_brand(client: TestClient) -> dict:
    """Create a freeform task with brand_kit_id and verify real HTML output."""
    assert client.get("/brand-kits").status_code == 200

    prompt = (
        "为「山岚咖啡」设计一张 900×1200 的春季新豆上市海报，"
        "主题文案「春风入杯」，画面采用暖白纸感、手作温度与克制的编辑出版物排版，"
        "需要清晰的主标题、副标题与底部品牌署名。"
    )

    # Avoid running the real background task twice; we will drive the orchestrator.
    original_exec = orchestrator_mod.TaskOrchestrator.execute_task

    async def _noop_exec(*args, **kwargs):
        return None

    orchestrator_mod.TaskOrchestrator.execute_task = _noop_exec  # type: ignore[method-assign]
    try:
        create_resp = client.post(
            "/tasks",
            json={
                "preset_id": "freeform_design",
                "prompt": prompt,
                "files": [],
                "brand_kit_id": "demo_coffee",
            },
        )
        assert create_resp.status_code == 200, create_resp.text
        created = create_resp.json()
        assert created["brand_kit_id"] == "demo_coffee"
        task_id = created["task_id"]
    finally:
        orchestrator_mod.TaskOrchestrator.execute_task = original_exec  # type: ignore[assignment]

    # Invalid kit must be rejected early.
    bad = client.post(
        "/tasks",
        json={"preset_id": "freeform_design", "prompt": prompt, "files": [], "brand_kit_id": "no_such_kit"},
    )
    assert bad.status_code == 404, bad.text

    # Skip VLM review for a focused P5 acceptance run (still real LLM + Playwright).
    original_inspect = orchestrator_mod.inspect_freeform_design

    async def _inspect_pass(_path, _prompt):
        return {"passed": True, "feedback": "P5 验收跳过 VLM 审图", "fix_instructions": ""}

    orchestrator_mod.inspect_freeform_design = _inspect_pass  # type: ignore[assignment]
    try:
        # Note: brand_kit_id is intentionally omitted to verify history recovery.
        done = asyncio.run(_run_task(task_id, prompt))
    finally:
        orchestrator_mod.inspect_freeform_design = original_inspect  # type: ignore[assignment]

    assert done["status"] == "done", f"Task failed: {done.get('error')}"
    design = done.get("design") or {}
    html = str(design.get("html") or "")
    assert "<html" in html.lower() and "</html>" in html.lower()
    assert design.get("brand_kit_id") == "demo_coffee", design.get("brand_kit_id")

    coffee = next(k for k in client.get("/brand-kits").json()["brand_kits"] if k["id"] == "demo_coffee")
    colors = coffee["colors"]
    for label, hex_value in colors.items():
        assert hex_value in html, f"brand color {label}={hex_value} missing from HTML"
    assert "山岚咖啡 · SHANLAN COFFEE" in html, "footer signature missing from HTML"
    assert "{{BRAND_LOGO}}" not in html, "logo placeholder was not replaced"
    assert 'id="brand-kit-lock"' in html

    output = Path(done["output_file"])
    assert output.exists() and output.stat().st_size > 20000, f"Invalid PNG: {output}"

    return {
        "task_id": task_id,
        "status": done["status"],
        "version": done["version"],
        "output_png": str(output),
        "png_kb": round(output.stat().st_size / 1024, 1),
        "brand_colors_hit": colors,
        "footer_signature_hit": True,
        "invalid_kit_rejected_404": True,
        "history_recovery_ok": True,
    }


def _check_consult_brand(client: TestClient) -> dict:
    """Verify POST /consult accepts brand_kit_id and injects the brand spec."""
    original_settings = consultant_mod.settings
    consultant_mod.settings = replace(original_settings, llm_api_key="")  # type: ignore[assignment]
    try:
        resp = client.post(
            "/consult",
            json={
                "message": (
                    "请做一张 900×1200 海报，采用极简杂志风，"
                    "主标题写「春风入杯」，副标题写「山岚咖啡 2026 春季新豆」"
                ),
                "session_id": "",
                "files": [],
                "brand_kit_id": "demo_coffee",
            },
        )
    finally:
        consultant_mod.settings = original_settings  # type: ignore[assignment]

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data.get("brand_kit_id") == "demo_coffee"
    assert data["status"] == "ready"
    assert "#A45A32" in data["refined_prompt"]
    assert "山岚咖啡 · SHANLAN COFFEE" in data["refined_prompt"]
    return {
        "status": data["status"],
        "brand_kit_id": data["brand_kit_id"],
        "refined_prompt_len": len(data["refined_prompt"]),
        "brand_spec_injected": True,
    }


def run_all_tests() -> None:
    asyncio.run(init_db())
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)

    print("[1/4] Font manager scan / @font-face / empty fallback ...")
    font_result = _check_font_manager()
    print("      PASSED")

    with TestClient(app) as client:
        print("[2/4] Brand Kit API / prompt / logo / series_dna lock ...")
        brand_result = _check_brand_kit_api(client)
        print("      PASSED")

        print("[3/4] freeform_design with brand_kit_id (real LLM + Playwright) ...")
        freeform_result = _check_freeform_with_brand(client)
        print("      PASSED")

        print("[4/4] POST /consult with brand_kit_id ...")
        consult_result = _check_consult_brand(client)
        print("      PASSED")

    print(
        json.dumps(
            {
                "fonts": font_result,
                "brand_kit": brand_result,
                "freeform_brand_task": freeform_result,
                "consult_brand": consult_result,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    run_all_tests()