"""Deterministic audit for template-rendered HTML.

The LLM-facing visual-noise rules (see ``providers/prompts/freeform_prompts.py``)
only ever reach **model-generated** HTML. Templates rendered by the
``engine: html`` track (``renderers/templates/*.html``) bypass the model
entirely: their copy and layout are static strings, so a hard-coded
``EDITORIAL MONOGRAPH · 2026`` eyebrow or a ``font-size: 19px`` caption would
ship unchecked.

This module closes that gap with a deterministic post-render scan that:

1. detects decorative hard-coded English / page-number labels in text nodes
   and strips the offending element, while preserving brand signatures and
   any text explicitly supplied by the user (brand kit signature, footer tag,
   CTA label, ...);
2. detects font sizes below the commercial floor (22px for poster / social /
   e-commerce canvases) in both inline CSS and SVG ``font-size`` attributes and
   lifts them to the floor.

The audit is intentionally conservative: it never rewrites prose, never
touches content that came from the brief, and reports everything it changed.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# Commercial minimum font size for poster / social / e-commerce canvases.
MIN_FONT_SIZE: int = 22

# 16:9 reporting decks follow their own rule: body text >= 16px, footer notes
# >= 13px. PPT templates therefore get a lower floor than poster templates.
MIN_FONT_SIZE_PPT: int = 16

# Font sizes below this are treated as "pixel art", not typography.
_IGNORED_BELOW: int = 4

_CSS_FONT_SIZE_RE = re.compile(r"font-size:\s*([0-9]+(?:\.[0-9]+)?)px")
_SVG_FONT_SIZE_RE = re.compile(r"font-size=\"([0-9]+(?:\.[0-9]+)?)\"")

# A text node is a decorative English candidate when it contains letters, all
# of them uppercase ASCII, and carries no CJK content. Lowercase latin words
# ("e.g.", "details") and CJK copy are never touched.
_DECORATIVE_NODE_RE = re.compile(
    r">([^<>]{3,120})<"
)

_LETTER_RE = re.compile(r"[A-Za-z]")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff]")

# Page-number / issue-number decorations that are plain lowercase-safe codes.
_CODE_DECORATION_RE = re.compile(
    r"^\s*(?:P|NO|NUM|VOL|FIG|PP|ISSUE|CHAPTER|EDITION)\s*[.\-–—]?\s*\d{1,3}\s*$",
    re.IGNORECASE,
)


class AuditFinding:
    """One deterministic finding produced by the template audit."""

    __slots__ = ("kind", "detail", "excerpt", "fixed")

    def __init__(self, kind: str, detail: str, excerpt: str = "", fixed: bool = False) -> None:
        self.kind = kind
        self.detail = detail
        self.excerpt = excerpt
        self.fixed = fixed

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "detail": self.detail,
            "excerpt": self.excerpt,
            "fixed": self.fixed,
        }

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"AuditFinding({self.kind!r}, {self.detail!r}, fixed={self.fixed})"


def min_font_size_for_template(template_name: str) -> int:
    """Return the font-size floor that applies to a given template."""
    name = (template_name or "").lower()
    if name.startswith("ppt_") or "ppt" in name:
        return MIN_FONT_SIZE_PPT
    return MIN_FONT_SIZE


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def _is_decorative_english(text: str) -> bool:
    """Return True when a text node looks like a hard-coded English ornament."""
    cleaned = _norm(text)
    if not cleaned or len(cleaned) < 3:
        return False
    if _CJK_RE.search(cleaned):
        return False
    letters = _LETTER_RE.findall(cleaned)
    if len(letters) < 3:
        return False
    if any(ch.islower() for ch in letters):
        return False
    if _CODE_DECORATION_RE.match(cleaned):
        return True
    # Pure uppercase word(s) plus optional digits/punctuation -> decoration.
    residual = re.sub(r"[A-Z0-9\s·•\-–—/.,:;'\"|&#+()\[\]]", "", cleaned)
    return not residual


def collect_allowed_texts(
    design_json: dict[str, Any] | None = None,
    brand_signatures: Iterable[str] = (),
) -> set[str]:
    """Collect every string that is legitimately allowed to look decorative.

    Brand signatures (e.g. ``ASTER WORKBENCH``) and brief-supplied strings
    (footer tag, CTA label, badge copy) must never be stripped.
    """
    allowed: set[str] = set()
    for sig in brand_signatures:
        if sig and sig.strip():
            allowed.add(_norm(sig))
            allowed.add(_norm(sig).upper())

    design = design_json if isinstance(design_json, dict) else {}
    candidates: list[Any] = [
        design.get("footer_tag"),
        design.get("eyebrow"),
    ]
    callout = design.get("callout_card")
    if isinstance(callout, dict):
        candidates.extend([callout.get("cta"), callout.get("kicker")])
    badges = design.get("badges")
    if isinstance(badges, list):
        candidates.extend(badges)
    theme = design.get("theme")
    if isinstance(theme, dict):
        candidates.append(theme.get("footer_signature"))

    for item in candidates:
        if isinstance(item, str) and item.strip():
            allowed.add(_norm(item))
            allowed.add(_norm(item).upper())

    # Split brand signatures on their separators: "山岚咖啡 · SHANLAN COFFEE"
    # contributes both the full string and its latin part.
    expanded: set[str] = set()
    for value in allowed:
        expanded.add(value)
        for part in re.split(r"[·•|/—–-]+", value):
            part = part.strip()
            if part:
                expanded.add(part)
                expanded.add(part.upper())
    return {v for v in expanded if v}


def _strip_decorative_nodes(html: str, allowed: set[str]) -> tuple[str, list[AuditFinding]]:
    findings: list[AuditFinding] = []
    out = html
    # Iterate because stripping one node shifts the remaining offsets.
    for _ in range(50):
        changed = False
        for match in list(_DECORATIVE_NODE_RE.finditer(out)):
            node = match.group(1)
            cleaned = _norm(node)
            if not cleaned or cleaned in allowed:
                continue
            if not _is_decorative_english(cleaned):
                continue
            # Remove the whole element that carries only this decorative text.
            element_re = re.compile(
                r"<([a-zA-Z][\w-]*)\b[^>]*>\s*" + re.escape(node) + r"\s*</\1>",
                re.IGNORECASE,
            )
            new_out, count = element_re.subn("", out, count=1)
            if count:
                findings.append(
                    AuditFinding(
                        kind="decorative_english",
                        detail=f"模板硬编码装饰英文串「{cleaned}」已移除",
                        excerpt=cleaned,
                        fixed=True,
                    )
                )
                out = new_out
                changed = True
                break
        if not changed:
            break
    return out, findings


def _lift_small_font_sizes(html: str, min_font_size: int = MIN_FONT_SIZE) -> tuple[str, list[AuditFinding]]:
    findings: list[AuditFinding] = []

    def _css_sub(match: re.Match[str]) -> str:
        value = float(match.group(1))
        if value >= min_font_size or value < _IGNORED_BELOW:
            return match.group(0)
        findings.append(
            AuditFinding(
                kind="font_size",
                detail=f"CSS 字号 {value:g}px 低于 {min_font_size}px 底线，已抬升至 {min_font_size}px",
                excerpt=match.group(0),
                fixed=True,
            )
        )
        return f"font-size: {min_font_size}px"

    def _svg_sub(match: re.Match[str]) -> str:
        value = float(match.group(1))
        if value >= min_font_size or value < _IGNORED_BELOW:
            return match.group(0)
        findings.append(
            AuditFinding(
                kind="font_size",
                detail=f"SVG 字号 {value:g}px 低于 {min_font_size}px 底线，已抬升至 {min_font_size}px",
                excerpt=match.group(0),
                fixed=True,
            )
        )
        return f'font-size="{min_font_size}"'

    out = _CSS_FONT_SIZE_RE.sub(_css_sub, html)
    out = _SVG_FONT_SIZE_RE.sub(_svg_sub, out)
    return out, findings


def audit_template_html(
    html: str,
    design_json: dict[str, Any] | None = None,
    brand_signatures: Iterable[str] = (),
    min_font_size: int = MIN_FONT_SIZE,
    apply_fixes: bool = True,
) -> tuple[str, list[AuditFinding]]:
    """Audit (and by default repair) template-rendered HTML.

    Returns the cleaned HTML plus the list of findings. When ``apply_fixes`` is
    False the HTML is returned unchanged and the findings still describe every
    violation, which is what the test-suite asserts against.
    """
    source = html or ""
    allowed = collect_allowed_texts(design_json, brand_signatures)

    findings: list[AuditFinding] = []

    stripped, deco_findings = _strip_decorative_nodes(source, allowed)
    findings.extend(deco_findings)

    sized, size_findings = _lift_small_font_sizes(stripped, min_font_size=min_font_size)
    findings.extend(size_findings)

    if apply_fixes:
        return sized, findings

    # Report-only mode: derive findings from the original document.
    report_findings: list[AuditFinding] = []
    for match in _DECORATIVE_NODE_RE.finditer(source):
        node = _norm(match.group(1))
        if not node or node in allowed:
            continue
        if _is_decorative_english(node):
            report_findings.append(
                AuditFinding(
                    kind="decorative_english",
                    detail=f"模板硬编码装饰英文串「{node}」",
                    excerpt=node,
                    fixed=False,
                )
            )
    for match in _CSS_FONT_SIZE_RE.finditer(source):
        value = float(match.group(1))
        if value < min_font_size and value >= _IGNORED_BELOW:
            report_findings.append(
                AuditFinding(
                    kind="font_size",
                    detail=f"CSS 字号 {value:g}px 低于 {min_font_size}px 底线",
                    excerpt=match.group(0),
                    fixed=False,
                )
            )
    for match in _SVG_FONT_SIZE_RE.finditer(source):
        value = float(match.group(1))
        if value < min_font_size and value >= _IGNORED_BELOW:
            report_findings.append(
                AuditFinding(
                    kind="font_size",
                    detail=f"SVG 字号 {value:g}px 低于 {min_font_size}px 底线",
                    excerpt=match.group(0),
                    fixed=False,
                )
            )
    return source, report_findings


def audit_report(findings: list[AuditFinding]) -> str:
    """Render findings as a compact human-readable audit trail."""
    if not findings:
        return "模板静态审计通过：未发现装饰性英文硬编码或低于字号底线的声明。"
    lines = [f"模板静态审计发现 {len(findings)} 处问题："]
    for item in findings:
        lines.append(f"  - [{item.kind}] {item.detail}")
    return "\n".join(lines)


__all__ = [
    "AuditFinding",
    "MIN_FONT_SIZE",
    "MIN_FONT_SIZE_PPT",
    "audit_report",
    "audit_template_html",
    "collect_allowed_texts",
    "min_font_size_for_template",
]
