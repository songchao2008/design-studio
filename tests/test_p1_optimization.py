"""Live regression tests for VLM image downsampling & Surgical HTML Patch mode."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.config import settings
from core.critic import inspect_freeform_design
from providers.llm_provider import apply_html_patches, generate_freeform_page_html
from providers.vlm_provider import _encode_image_for_vlm


def _find_2x_png() -> Path:
    preferred = settings.outputs_dir / "task_befd8cf4f0ed_v1_p1.png"
    if preferred.exists():
        return preferred
    candidates = sorted(
        settings.outputs_dir.glob("task_*_p1.png"),
        key=lambda p: p.stat().st_size,
        reverse=True,
    )
    if candidates:
        return candidates[0]
    raise FileNotFoundError("outputs/ 下未找到可用于 VLM 压缩测试的 2x PNG 图片")


async def run_all_tests() -> None:
    # 1. Test VLM downsampling & compression + live inspect_freeform_design speed
    sample_png = _find_2x_png()
    orig_bytes = sample_png.stat().st_size
    data_url = _encode_image_for_vlm(sample_png, max_side=960, quality=80)
    assert data_url.startswith("data:image/jpeg;base64,")
    b64_part = data_url.split(",", 1)[1]
    jpeg_bytes = len(base64.b64decode(b64_part))
    assert jpeg_bytes < 150 * 1024, f"Expected compressed JPEG < 150KB, got {jpeg_bytes / 1024:.1f}KB"

    t0 = time.perf_counter()
    vlm_res = await inspect_freeform_design(
        sample_png,
        "第 1/4 页《普通人用 AI 提效的 3 个真实场景》（非对称极简杂志封面）",
    )
    vlm_elapsed = time.perf_counter() - t0
    assert isinstance(vlm_res, dict) and "passed" in vlm_res and "feedback" in vlm_res
    print(
        f"[1/2] VLM Compression & Speed PASSED: {orig_bytes / 1024:.1f}KB -> {jpeg_bytes / 1024:.1f}KB, "
        f"elapsed={vlm_elapsed:.2f}s, passed={vlm_res['passed']}, feedback={vlm_res['feedback']}"
    )

    # 2. Test apply_html_patches unit check + live generate_freeform_page_html Surgical Patch
    svg_block = (
        '<svg id="immutable-sundial-svg" width="240" height="240" viewBox="0 0 240 240">\n'
        '      <circle cx="120" cy="120" r="96" stroke="#191815" stroke-width="1.5" fill="none" />\n'
        '      <line x1="120" y1="24" x2="120" y2="120" stroke="#D65A3A" stroke-width="3" />\n'
        '      <circle cx="120" cy="120" r="5" fill="#D65A3A" />\n'
        "    </svg>"
    )
    footer_block = (
        '<footer class="editorial-colophon" data-fingerprint="KEEP-EXACT-9941">\n'
        '      <span>普通人 AI 提效手册 · 2026</span>\n'
        '      <span>ISSUE 01 / ARCHIVE</span>\n'
        "    </footer>"
    )
    test_html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: 900px;
    height: 1200px;
    overflow: hidden;
    background: #F4F0E8;
    color: #191815;
    font-family: "PingFang SC", "Microsoft YaHei", "Noto Sans SC", sans-serif;
  }}
  .canvas {{
    width: 900px;
    height: 1200px;
    padding: 64px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }}
  .main-title {{
    font-size: 76px;
    line-height: 1.15;
    font-weight: 900;
    color: #191815;
  }}
  .subtitle {{
    font-size: 28px;
    color: #6D675E;
    margin-top: 18px;
  }}
</style>
</head>
<body>
  <div class="canvas">
    <header>AI EFFICIENCY NOTES · 01 / 04</header>
    <main>
      <h1 class="main-title">普通人用 AI 提效的 3 个真实场景</h1>
      <p class="subtitle">把重复留给工具，把创造留给自己</p>
      {svg_block}
    </main>
    {footer_block}
  </div>
</body>
</html>"""

    # Quick unit check on apply_html_patches
    unit_patched, applied, failed = apply_html_patches(
        test_html,
        [{"old": "color: #191815;\n  }", "new": "color: #166534;\n  }"}],
    )
    assert applied == 1 and failed == 0 and "#166534" in unit_patched

    # Live LLM surgical patch call via generate_freeform_page_html
    series_dna = {
        "style_name": "暖白极简杂志风",
        "palette": {"background_hex": "#F4F0E8", "ink_primary_hex": "#191815", "accent_hex": "#D65A3A"},
    }
    page_spec = {
        "page_no": 1,
        "layout_archetype": "asymmetric_editorial_cover",
        "title": "普通人用 AI 提效的 3 个真实场景",
        "subtitle": "把重复留给工具，把创造留给自己",
    }
    t1 = time.perf_counter()
    patched_html = await generate_freeform_page_html(
        series_dna=series_dna,
        page_spec=page_spec,
        total_pages=4,
        canvas={"width": 900, "height": 1200},
        current_html=test_html,
        fix_instructions="仅把 .main-title 的主标题颜色 color 改为 #166534，其他所有元素、SVG 节点和页脚一字不动",
    )
    patch_elapsed = time.perf_counter() - t1

    assert "#166534" in patched_html.lower() or "#166534" in patched_html, "Target color #166534 not found in patched HTML"
    assert svg_block in patched_html, "Immutable SVG block drifted during surgical patch!"
    assert footer_block in patched_html, "Immutable footer block drifted during surgical patch!"

    print(
        f"[2/2] Surgical Patch Anti-Drift PASSED in {patch_elapsed:.2f}s: "
        "#166534 applied, SVG & footer 100% byte-identical!"
    )
    print(
        json.dumps(
            {
                "sample_png": str(sample_png),
                "orig_kb": round(orig_bytes / 1024.0, 1),
                "compressed_kb": round(jpeg_bytes / 1024.0, 1),
                "vlm_elapsed_sec": round(vlm_elapsed, 2),
                "vlm_result": vlm_res,
                "surgical_patch_elapsed_sec": round(patch_elapsed, 2),
                "color_updated_to_166534": "#166534" in patched_html.lower(),
                "svg_100_percent_intact": svg_block in patched_html,
                "footer_100_percent_intact": footer_block in patched_html,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(run_all_tests())
