"""Document text extractor for Word, PDF, PowerPoint, Markdown, and plain text."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Iterable

SUPPORTED_DOC_EXTENSIONS = {".docx", ".pdf", ".pptx", ".md", ".txt"}
SUPPORTED_TABLE_EXTENSIONS = {".csv", ".xlsx"}


def is_document_file(file_path: str | Path) -> bool:
    """Return True if the path ends with a supported document extension."""
    return Path(file_path).suffix.lower() in SUPPORTED_DOC_EXTENSIONS


def is_tabular_file(file_path: str | Path) -> bool:
    """Return True if the path ends with .csv or .xlsx."""
    return Path(file_path).suffix.lower() in SUPPORTED_TABLE_EXTENSIONS


def _truncate_text(text: str, max_chars: int) -> str:
    """Truncate text cleanly at max_chars while keeping line boundaries when possible."""
    cleaned = text.strip()
    if max_chars <= 0 or len(cleaned) <= max_chars:
        return cleaned

    cutoff = cleaned.rfind("\n", 0, max_chars)
    if cutoff < max_chars * 0.6:
        cutoff = max_chars
    head = cleaned[:cutoff].rstrip()
    return f"{head}\n\n[...原文过长，已按 {max_chars} 字符上限自动截断（总长 {len(cleaned)} 字符）...]"


def _join_non_empty(parts: Iterable[str]) -> str:
    return "\n".join(part.strip() for part in parts if part and part.strip())


def _extract_docx(path: Path) -> str:
    from docx import Document

    doc = Document(str(path))
    sections: list[str] = []

    para_lines: list[str] = []
    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style_name = (para.style.name or "").lower() if para.style else ""
        if "heading 1" in style_name or "title" in style_name:
            para_lines.append(f"# {text}")
        elif "heading 2" in style_name:
            para_lines.append(f"## {text}")
        elif "heading" in style_name:
            para_lines.append(f"### {text}")
        else:
            para_lines.append(text)

    if para_lines:
        sections.append("=== 文档正文 ===\n" + "\n".join(para_lines))

    for idx, table in enumerate(doc.tables, start=1):
        rows_text: list[str] = []
        for row in table.rows:
            cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
            if any(cells):
                rows_text.append(" | ".join(cells))
        if rows_text:
            sections.append(f"=== 表格 {idx} ===\n" + "\n".join(rows_text))

    return "\n\n".join(sections)


def _extract_pdf(path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    pages_text: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        page_content = (page.extract_text() or "").strip()
        if page_content:
            pages_text.append(f"--- 第 {idx} 页 ---\n{page_content}")
    return "\n\n".join(pages_text)


def _extract_pptx(path: Path) -> str:
    from pptx import Presentation

    prs = Presentation(str(path))
    slides_text: list[str] = []
    for idx, slide in enumerate(prs.slides, start=1):
        title = ""
        if slide.shapes.title and slide.shapes.title.has_text_frame:
            title = slide.shapes.title.text_frame.text.strip()

        body_parts: list[str] = []
        for shape in slide.shapes:
            if slide.shapes.title and shape == slide.shapes.title:
                continue
            if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                txt = shape.text_frame.text.strip()
                if txt:
                    body_parts.append(txt)
            elif getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                    if any(cells):
                        body_parts.append(" | ".join(cells))

        header = f"--- 第 {idx} 页" + (f"：{title}" if title else "") + " ---"
        body = _join_non_empty(body_parts)
        if title or body:
            slides_text.append(f"{header}\n{body}".strip())
    return "\n\n".join(slides_text)


def _extract_plain_text(path: Path) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def extract_text_from_file(file_path: Path, max_chars: int = 12000) -> str:
    """Extract readable structured text from .docx, .pdf, .pptx, .md, or .txt."""
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"文档文件不存在：{path}")

    suffix = path.suffix.lower()
    if suffix == ".docx":
        raw_text = _extract_docx(path)
    elif suffix == ".pdf":
        raw_text = _extract_pdf(path)
    elif suffix == ".pptx":
        raw_text = _extract_pptx(path)
    elif suffix in {".md", ".txt"}:
        raw_text = _extract_plain_text(path)
    else:
        raise ValueError(f"不支持的文档格式：{suffix}（仅支持 .docx/.pdf/.pptx/.md/.txt）")

    return _truncate_text(raw_text, max_chars=max_chars)


def _cell_to_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def parse_tabular_file(
    file_path: Path,
    max_rows: int = 30,
) -> dict[str, Any]:
    """Parse a .csv or .xlsx file into normalized columns and row dicts (capped at max_rows)."""
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"表格文件不存在：{path}")

    suffix = path.suffix.lower()
    raw_rows: list[list[str]] = []

    if suffix == ".csv":
        text = _extract_plain_text(path)
        reader = csv.reader(text.splitlines())
        for row in reader:
            cleaned = [c.strip() for c in row]
            if any(cleaned):
                raw_rows.append(cleaned)
    elif suffix == ".xlsx":
        from openpyxl import load_workbook

        wb = load_workbook(filename=str(path), read_only=True, data_only=True)
        try:
            ws = wb.active
            if ws is not None:
                for row in ws.iter_rows(values_only=True):
                    cleaned = [_cell_to_str(c) for c in row]
                    if any(cleaned):
                        raw_rows.append(cleaned)
        finally:
            wb.close()
    else:
        raise ValueError(f"不支持的表格格式：{suffix}（仅支持 .csv / .xlsx）")

    if len(raw_rows) < 2:
        raise ValueError(f"表格至少需要表头行和 1 行数据：{path.name}")

    headers: list[str] = []
    seen: set[str] = set()
    for idx, h in enumerate(raw_rows[0]):
        col = h.strip() or f"col_{idx + 1}"
        if col in seen:
            col = f"{col}_{idx + 1}"
        seen.add(col)
        headers.append(col)

    data_rows: list[dict[str, str]] = []
    for raw in raw_rows[1:]:
        row_dict: dict[str, str] = {}
        has_val = False
        for idx, col in enumerate(headers):
            val = raw[idx].strip() if idx < len(raw) else ""
            row_dict[col] = val
            if val:
                has_val = True
        if has_val:
            data_rows.append(row_dict)

    if not data_rows:
        raise ValueError(f"表格中没有有效数据行：{path.name}")

    total_rows = len(data_rows)
    cap = max(1, int(max_rows))
    truncated = total_rows > cap
    return {
        "columns": headers,
        "rows": data_rows[:cap],
        "total_rows": total_rows,
        "truncated": truncated,
        "source_file": str(path),
    }
