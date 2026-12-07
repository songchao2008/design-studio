"""Local commercial font discovery and offline @font-face CSS generation.

Scans ``assets/fonts/`` for .ttf/.otf/.woff2 files, maps file names to a stable
``font-family`` name, and emits ``@font-face`` rules that point to absolute
``file:///`` URLs so Playwright/Chromium loads Chinese fonts 100% offline.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.config import settings

SUPPORTED_FONT_SUFFIXES = {".ttf", ".otf", ".woff2"}

# (filename prefix matcher, canonical family, Chinese style tag, priority)
_KNOWN_FAMILIES: list[tuple[tuple[str, ...], str, str]] = [
    (("smileysans", "smiley-sans", "smiley"), "SmileySans", "潮酷标题"),
    (("lxgwwenkai", "lxgw-wenkai", "wenkai"), "LXGWWenKai", "手写文艺"),
    (("sourcehanserif", "source-han-serif"), "SourceHanSerifSC", "杂志宋体"),
    (("sourcehansans", "source-han-sans"), "SourceHanSansSC", "现代黑体"),
    (("notoserifsc", "noto-serif-sc", "notoserif"), "NotoSerifSC", "杂志宋体"),
    (("notosanssc", "noto-sans-sc", "notosans"), "NotoSansSC", "现代黑体"),
    (("alibabapuhuiti", "alibaba-puhui", "puhuiti"), "AlibabaPuHuiTi", "现代黑体"),
    (("misans", "mi-sans"), "MiSans", "现代黑体"),
    (("opposans", "oppo-sans"), "OPPOSans", "现代黑体"),
    (("harmonysans", "harmony-sans"), "HarmonyOS_Sans_SC", "现代黑体"),
    (("fzshusong", "fz-shu-song", "shusong"), "FZShuSong", "杂志宋体"),
    (("zcoolkuaile", "zcool-kuaile"), "ZCOOLKuaiLe", "潮酷标题"),
    (("zcoolxiaowei", "zcool-xiaowei"), "ZCOOLXiaoWei", "杂志宋体"),
]

_WEIGHT_TOKENS: list[tuple[str, int]] = [
    ("extralight", 200),
    ("ultralight", 200),
    ("semibold", 600),
    ("demibold", 600),
    ("extrabold", 800),
    ("ultrabold", 800),
    ("regular", 400),
    ("normal", 400),
    ("book", 400),
    ("medium", 500),
    ("light", 300),
    ("heavy", 900),
    ("black", 900),
    ("bold", 700),
    ("thin", 100),
]

_STRIP_TOKENS = {
    "regular",
    "normal",
    "book",
    "medium",
    "light",
    "heavy",
    "black",
    "bold",
    "thin",
    "semibold",
    "demibold",
    "extralight",
    "ultralight",
    "extrabold",
    "ultrabold",
    "italic",
    "oblique",
    "variable",
    "vf",
    "wght",
    "ttf",
    "otf",
    "woff2",
}


def _default_font_dir() -> Path:
    """Resolve the assets/fonts directory (overridable for tests / deployments)."""
    return (settings.base_dir / "assets" / "fonts").resolve()


FONT_DIR: Path = _default_font_dir()


def _ensure_font_dir() -> Path:
    """Create the font directory if missing and return it."""
    FONT_DIR.mkdir(parents=True, exist_ok=True)
    return FONT_DIR


def _canonical_family(stem: str) -> tuple[str, str]:
    """Map a font file stem to (canonical family, Chinese style tag)."""
    normalized = re.sub(r"[\s_]+", "-", stem.strip()).lower()
    compact = normalized.replace("-", "")
    for prefixes, family, style_tag in _KNOWN_FAMILIES:
        if any(compact.startswith(p.replace("-", "")) or normalized.startswith(p) for p in prefixes):
            return family, style_tag

    # Unknown font: strip weight/style tokens and convert to a safe CamelCase family.
    parts = re.split(r"[-_\s]+", stem.strip())
    kept = [p for p in parts if p and p.lower() not in _STRIP_TOKENS]
    base = kept[0] if kept else (parts[0] if parts else "CustomFont")
    base = re.sub(r"[^0-9A-Za-z]", "", base) or "CustomFont"
    if base[0].isdigit():
        base = "Font" + base
    return base, "自定义字体"


def _guess_weight_style(stem: str) -> tuple[int, str]:
    """Guess font-weight and font-style from a file name."""
    lowered = stem.lower().replace("_", "-")
    weight = 400
    for token, value in _WEIGHT_TOKENS:
        if token in lowered:
            weight = value
            break
    style = "italic" if ("italic" in lowered or "oblique" in lowered) else "normal"
    return weight, style


def _format_for_suffix(suffix: str) -> str:
    """Return the CSS src() format hint for a font suffix."""
    return {
        ".ttf": "truetype",
        ".otf": "opentype",
        ".woff2": "woff2",
    }.get(suffix.lower(), "truetype")


def _scan_font_files() -> list[dict[str, Any]]:
    """Scan the font directory and return per-file metadata."""
    directory = _ensure_font_dir()
    files: list[dict[str, Any]] = []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_FONT_SUFFIXES:
            continue
        family, style_tag = _canonical_family(path.stem)
        weight, font_style = _guess_weight_style(path.stem)
        files.append(
            {
                "name": family,
                "family": family,
                "style_tag": style_tag,
                "weight": weight,
                "font_style": font_style,
                "path": str(path.resolve()),
                "filename": path.name,
                "suffix": path.suffix.lower(),
            }
        )
    return files


def get_available_fonts() -> list[dict[str, Any]]:
    """Return deduplicated local font families with style tags and file info.

    Example item::

        {
          "name": "LXGWWenKai",
          "style_tag": "手写文艺",
          "files": ["D:/.../LXGWWenKai-Regular.ttf"],
          "weights": [400],
          "path": "D:/.../LXGWWenKai-Regular.ttf"
        }
    """
    grouped: dict[str, dict[str, Any]] = {}
    for item in _scan_font_files():
        family = str(item["family"])
        entry = grouped.setdefault(
            family,
            {
                "name": family,
                "family": family,
                "style_tag": str(item["style_tag"]),
                "files": [],
                "weights": [],
                "path": str(item["path"]),
                "filename": str(item["filename"]),
            },
        )
        entry["files"].append(str(item["path"]))
        if int(item["weight"]) not in entry["weights"]:
            entry["weights"].append(int(item["weight"]))
    for entry in grouped.values():
        entry["weights"] = sorted(entry["weights"])
    order = {family: idx for idx, (_, family, _) in enumerate(_KNOWN_FAMILIES)}
    return sorted(grouped.values(), key=lambda f: (order.get(str(f["name"]), 999), str(f["name"])))


def build_font_face_css() -> str:
    """Build ``@font-face`` CSS with absolute ``file:///`` sources for all local fonts.

    Returns an empty string when no usable font files exist, allowing the renderer
    to fall back silently to system fonts.
    """
    rules: list[str] = []
    for item in _scan_font_files():
        family = str(item["family"])
        try:
            uri = Path(str(item["path"])).as_uri()
        except ValueError:
            continue
        fmt = _format_for_suffix(str(item["suffix"]))
        rules.append(
            "@font-face {\n"
            f'  font-family: "{family}";\n'
            f'  src: url("{uri}") format("{fmt}");\n'
            f"  font-weight: {int(item['weight'])};\n"
            f"  font-style: {item['font_style']};\n"
            "  font-display: block;\n"
            "}"
        )
    if not rules:
        return ""
    return '<style id="local-commercial-fonts">\n' + "\n".join(rules) + "\n</style>"


def get_font_prompt_catalog() -> str:
    """Return a compact Chinese prompt block describing available local fonts."""
    fonts = get_available_fonts()
    if not fonts:
        return (
            "【本地字体库】当前 assets/fonts/ 为空，请使用系统中文字体回退链："
            '`"PingFang SC", "Microsoft YaHei", "Noto Sans SC", sans-serif`；'
            "古典/杂志风格可使用 \"Songti SC\", \"STSong\", \"KaiTi\", \"SimSun\" 等本地衬线栈。"
        )
    lines = ["【本地商用字体库（已离线注入，可直接用于 font-family，严禁引入外部网络字体）】"]
    for item in fonts:
        weights = "/".join(str(w) for w in item.get("weights") or [])
        lines.append(
            f'- `{item["name"]}`（{item["style_tag"]}'
            + (f"，可用字重 {weights}" if weights else "")
            + "）"
        )
    lines.append(
        "请根据画面调性点选 1 款标题字体与 1 款正文字体，并始终在末尾保留 "
        '`"PingFang SC", "Microsoft YaHei", "Noto Sans SC", sans-serif` 兜底。'
    )
    return "\n".join(lines)


__all__ = [
    "FONT_DIR",
    "SUPPORTED_FONT_SUFFIXES",
    "build_font_face_css",
    "get_available_fonts",
    "get_font_prompt_catalog",
]