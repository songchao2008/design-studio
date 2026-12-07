"""Download 2~3 free-for-commercial-use Chinese fonts into assets/fonts/.

The script is intentionally fail-soft: if the network is restricted, a mirror is
down, or the target directory is empty afterwards, it prints a clear notice and
exits with code 0 so it never blocks rendering (the engine falls back to system
fonts automatically).

Usage:
    python scripts/download_free_fonts.py
    python scripts/download_free_fonts.py --force
"""

from __future__ import annotations

import argparse
import io
import sys
import zipfile
from pathlib import Path
from typing import Iterable
from urllib.error import URLError
from urllib.request import Request, urlopen

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

ROOT_DIR = Path(__file__).resolve().parent.parent
FONT_DIR = ROOT_DIR / "assets" / "fonts"
USER_AGENT = "DesignStudioEngine/1.0 (+local font setup)"

# Each source lists one or more candidate URLs; the first working one wins.
# All fonts below are open-source and free for commercial use.
FONT_SOURCES: list[dict[str, object]] = [
    {
        "label": "得意黑 SmileySans",
        "filename": "SmileySans-Oblique.ttf",
        "urls": [
            "https://github.com/atelier-anchor/smiley-sans/releases/download/v2.0.1/smiley-sans-v2.0.1.zip",
        ],
        "archive": True,
    },
    {
        "label": "霞鹜文楷 LXGW WenKai",
        "filename": "LXGWWenKai-Regular.ttf",
        "urls": [
            "https://github.com/lxgw/LxgwWenKai/releases/download/v1.510/LXGWWenKai-Regular.ttf",
            "https://cdn.jsdelivr.net/gh/lxgw/LxgwWenKai@v1.510/fonts/TTF/LXGWWenKai-Regular.ttf",
        ],
        "archive": False,
    },
    {
        "label": "思源黑体 Source Han Sans SC",
        "filename": "SourceHanSansSC-Regular.otf",
        "urls": [
            "https://github.com/adobe-fonts/source-han-sans/raw/release/OTF/SimplifiedChinese/SourceHanSansSC-Regular.otf",
            "https://cdn.jsdelivr.net/gh/adobe-fonts/source-han-sans@release/OTF/SimplifiedChinese/SourceHanSansSC-Regular.otf",
        ],
        "archive": False,
    },
]


def _download(url: str, timeout: int = 35) -> bytes:
    """Download a URL with a browser-like User-Agent."""
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with urlopen(request, timeout=timeout) as response:  # noqa: S310 - explicit https sources
        return response.read()


def _extract_font_bytes(blob: bytes, target_name: str) -> bytes | None:
    """Extract the desired font file from a ZIP archive, or return None."""
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            candidates = [
                name
                for name in archive.namelist()
                if name.lower().endswith((".ttf", ".otf", ".woff2"))
            ]
            if not candidates:
                return None
            exact = [n for n in candidates if Path(n).name == target_name]
            chosen = exact[0] if exact else candidates[0]
            return archive.read(chosen)
    except zipfile.BadZipFile:
        return None


def _existing_font_names() -> set[str]:
    """Return lower-case font file names already present."""
    if not FONT_DIR.exists():
        return set()
    return {p.name.lower() for p in FONT_DIR.iterdir() if p.is_file()}


def _download_source(source: dict[str, object], force: bool, existing: set[str]) -> bool:
    """Try all mirrors for one font source. Return True when a file was written."""
    filename = str(source["filename"])
    label = str(source["label"])
    if not force and filename.lower() in existing:
        print(f"[skip] {label} 已存在：{filename}")
        return True

    for url in source.get("urls") or []:
        url = str(url)
        try:
            print(f"[fetch] {label} <- {url}")
            blob = _download(url)
            if source.get("archive"):
                blob = _extract_font_bytes(blob, filename) or b""
            if not blob:
                print(f"[warn] {label} 下载内容为空，尝试下一个镜像。")
                continue
            if len(blob) < 20 * 1024:
                print(f"[warn] {label} 文件过小（{len(blob)} bytes），可能被拦截，尝试下一个镜像。")
                continue
            target = FONT_DIR / filename
            target.write_bytes(blob)
            existing.add(filename.lower())
            print(f"[ok]   已保存 {target} ({len(blob) / 1024 / 1024:.2f} MB)")
            return True
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            print(f"[warn] {label} 下载失败：{exc}")
        except Exception as exc:  # pragma: no cover - defensive
            print(f"[warn] {label} 意外错误：{exc}")
    print(f"[skip] {label} 所有镜像均不可用，保持系统字体回退。")
    return False


def _iter_sources(only: Iterable[str] | None = None) -> list[dict[str, object]]:
    if not only:
        return list(FONT_SOURCES)
    wanted = {name.strip().lower() for name in only}
    return [s for s in FONT_SOURCES if any(w in str(s["label"]).lower() or w in str(s["filename"]).lower() for w in wanted)]


def main() -> int:
    parser = argparse.ArgumentParser(description="下载免费可商用中文字体到 assets/fonts/")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的字体文件")
    parser.add_argument("--only", nargs="*", help="只下载指定字体（支持 label 或文件名关键字）")
    args = parser.parse_args()

    FONT_DIR.mkdir(parents=True, exist_ok=True)
    existing = _existing_font_names()
    success = 0

    for source in _iter_sources(args.only):
        if _download_source(source, force=args.force, existing=existing):
            success += 1

    fonts = sorted(p.name for p in FONT_DIR.iterdir() if p.is_file() and p.suffix.lower() in {".ttf", ".otf", ".woff2"})
    print("\n" + "=" * 60)
    if fonts:
        print(f"字体库就绪：{len(fonts)} 个文件")
        for name in fonts:
            print(f"  - {name}")
        print("渲染器会自动生成 @font-face 并离线加载。")
    else:
        print("字体目录为空：网络可能受限。引擎将平稳回退到系统字体，不影响出图。")
    print("=" * 60)
    # Always exit 0: font download is an optional enhancement, never a blocker.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())