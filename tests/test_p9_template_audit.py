"""Unit tests for the deterministic template audit (P0).

Covers three scenarios required by the spec:
  1. templates containing hard-coded decorative English labels;
  2. templates containing font sizes below the 22px commercial floor;
  3. compliant templates (including brand signatures) that must stay intact.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.template_audit import (  # noqa: E402
    MIN_FONT_SIZE,
    MIN_FONT_SIZE_PPT,
    audit_report,
    audit_template_html,
    collect_allowed_texts,
    min_font_size_for_template,
)


def _sample_with_english() -> str:
    return """
    <div class="wrap">
      <header class="masthead">
        <span class="masthead-issue">冬季养生指南</span>
        <span>EDITORIAL MONOGRAPH · 2026</span>
      </header>
      <main>
        <h1>冬天把身体养好</h1>
        <p class="subtitle">节气食补与作息调整</p>
      </main>
      <footer class="folio-bar">
        <span>ARCHIVE / P.01</span>
      </footer>
    </div>
    """


def _sample_with_small_fonts() -> str:
    return """
    <style>
      .masthead { font-size: 19px; }
      .note-kicker { font-size: 20px; }
      .note-cta { font-size: 21px; }
      .title { font-size: 76px; }
      .fine { font-size: 2px; }
    </style>
    <svg viewBox="0 0 100 100">
      <text x="10" y="20" font-size="14">节点</text>
      <text x="10" y="40" font-size="24">流程</text>
    </svg>
    """


def _sample_compliant() -> str:
    return """
    <style>
      .title { font-size: 76px; }
      .subtitle { font-size: 28px; }
      .tag { font-size: 22px; }
    </style>
    <div class="wrap">
      <span class="brand">星枢工作台工坊 · ASTER WORKBENCH</span>
      <p class="copy">AI 应用与工作台定制</p>
    </div>
    """


def test_decorative_english_is_detected_and_stripped() -> None:
    html = _sample_with_english()
    cleaned, findings = audit_template_html(html)

    kinds = {f.kind for f in findings}
    assert "decorative_english" in kinds, findings
    assert "EDITORIAL MONOGRAPH · 2026" not in cleaned
    assert "ARCHIVE / P.01" not in cleaned
    # Brief-supplied Chinese copy must survive untouched.
    assert "冬季养生指南" in cleaned
    assert "冬天把身体养好" in cleaned
    assert "节气食补与作息调整" in cleaned


def test_report_only_mode_does_not_mutate() -> None:
    html = _sample_with_english()
    returned, findings = audit_template_html(html, apply_fixes=False)
    assert returned == html
    assert any(f.kind == "decorative_english" for f in findings)
    assert any(not f.fixed for f in findings)


def test_small_font_sizes_are_lifted_to_floor() -> None:
    html = _sample_with_small_fonts()
    cleaned, findings = audit_template_html(html)

    size_findings = [f for f in findings if f.kind == "font_size"]
    assert size_findings, findings
    assert "font-size: 19px" not in cleaned
    assert "font-size: 20px" not in cleaned
    assert "font-size: 21px" not in cleaned
    assert f"font-size: {MIN_FONT_SIZE}px" in cleaned
    # Compliant sizes stay untouched.
    assert "font-size: 76px" in cleaned
    # Sub-4px values are pixel art, not typography.
    assert "font-size: 2px" in cleaned
    # SVG text attributes are covered too.
    assert 'font-size="14"' not in cleaned
    assert f'font-size="{MIN_FONT_SIZE}"' in cleaned
    assert 'font-size="24"' in cleaned


def test_compliant_template_is_untouched() -> None:
    html = _sample_compliant()
    cleaned, findings = audit_template_html(
        html,
        design_json={"footer_tag": "星枢工作台工坊 · ASTER WORKBENCH"},
    )
    assert findings == [], findings
    assert cleaned == html
    assert "ASTER WORKBENCH" in cleaned


def test_brand_signature_is_never_stripped() -> None:
    html = '<div><span>山岚咖啡 · SHANLAN COFFEE</span></div>'
    cleaned, findings = audit_template_html(
        html,
        brand_signatures=["山岚咖啡 · SHANLAN COFFEE"],
    )
    assert findings == [], findings
    assert "SHANLAN COFFEE" in cleaned


def test_collect_allowed_texts_expands_brand_parts() -> None:
    allowed = collect_allowed_texts(
        {"footer_tag": "山岚咖啡 · SHANLAN COFFEE"},
        brand_signatures=["星枢工作台工坊 · ASTER WORKBENCH"],
    )
    assert "ASTER WORKBENCH" in allowed
    assert "SHANLAN COFFEE" in allowed


def test_audit_report_is_readable() -> None:
    _, findings = audit_template_html(_sample_with_english())
    report = audit_report(findings)
    assert "decorative_english" in report
    _, clean_findings = audit_template_html(_sample_compliant())
    assert "通过" in audit_report(clean_findings)


def test_real_templates_have_no_violations() -> None:
    """The shipped template library must pass the audit itself."""
    from core.template_audit import min_font_size_for_template

    tpl_dir = ROOT / "renderers" / "templates"
    offenders: list[str] = []
    for tpl in sorted(tpl_dir.glob("*.html")):
        source = tpl.read_text(encoding="utf-8")
        floor = min_font_size_for_template(tpl.name)
        _, findings = audit_template_html(source, min_font_size=floor, apply_fixes=False)
        for f in findings:
            if f.kind == "font_size":
                offenders.append(f"{tpl.name}: {f.detail}")
    assert not offenders, "\n".join(offenders)


def test_ppt_templates_use_the_lower_ppt_floor() -> None:
    """16:9 decks follow their own 16px rule, poster templates use 22px."""
    from core.template_audit import min_font_size_for_template

    assert min_font_size_for_template("ppt_slide_01.html") == MIN_FONT_SIZE_PPT
    assert min_font_size_for_template("xhs_cover_01.html") == MIN_FONT_SIZE
    assert min_font_size_for_template("ecom_hero_01.html") == MIN_FONT_SIZE


def test_shipped_templates_contain_no_decorative_english_text_nodes() -> None:
    """No template may hard-code an uppercase English ornament as visible copy."""
    tpl_dir = ROOT / "renderers" / "templates"
    offenders: list[str] = []
    for tpl in sorted(tpl_dir.glob("*.html")):
        source = tpl.read_text(encoding="utf-8")
        _, findings = audit_template_html(source, apply_fixes=False)
        for f in findings:
            if f.kind == "decorative_english":
                offenders.append(f"{tpl.name}: {f.excerpt}")
    assert not offenders, "\n".join(offenders)


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"[PASS] {name}")
            except AssertionError as exc:
                failures += 1
                print(f"[FAIL] {name}: {exc}")
    print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
    raise SystemExit(1 if failures else 0)
