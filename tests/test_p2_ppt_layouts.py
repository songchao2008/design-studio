"""P2 unit test: five complementary native PPT layouts (template track, no LLM)."""

from __future__ import annotations

import sys
from pathlib import Path

from pptx import Presentation

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.config import settings
from core.orchestrator import PresetRegistry
from providers.llm_provider import _build_mock_initial_design
from renderers.export_renderer import export_slides_to_pptx
from renderers.pptx_renderer import normalize_ppt_pages

EXPECTED = {"cover", "split_cards", "kpi_grid", "timeline", "closing"}


def _slide_text(slide) -> str:  # noqa: ANN001
    return "\n".join(
        sh.text_frame.text.strip()
        for sh in slide.shapes
        if sh.has_text_frame and sh.text_frame.text.strip()
    )


def main() -> None:
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)
    preset = PresetRegistry().get_preset("office_doc_to_ppt")
    assert preset is not None

    design = _build_mock_initial_design(preset, "企业级 AI 智能体工作流落地解决方案")
    pages = normalize_ppt_pages(design["pages"])
    layouts = [p["layout_type"] for p in pages]
    assert layouts == ["cover", "split_cards", "kpi_grid", "timeline", "closing"], layouts
    assert set(layouts) == EXPECTED

    output = (settings.outputs_dir / "_unit_ppt_layouts_v1.pptx").resolve()
    export_slides_to_pptx(
        slides_data=pages,
        bg_images=None,
        output_pptx=output,
        theme=design.get("theme"),
    )

    prs = Presentation(str(output))
    slides = list(prs.slides)
    assert len(slides) == 5, len(slides)
    assert abs(prs.slide_width / prs.slide_height - 16 / 9) < 0.01
    texts = [_slide_text(s) for s in slides]
    for idx, text in enumerate(texts, 1):
        assert len(text) >= 8, f"第 {idx} 页缺少可编辑文本"

    kpi_values = [
        f"{m['value']}{m['unit']}"
        for m in (pages[2].get("key_metrics") or [])
        if m.get("value")
    ]
    assert kpi_values
    for value in kpi_values:
        assert value not in texts[0], f"封面泄露 KPI: {value}"

    print("P2 PPT LAYOUT UNIT TEST PASSED")
    print("layouts:", " -> ".join(layouts))
    print("pptx   :", output)


if __name__ == "__main__":
    main()