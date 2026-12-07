"""Commercial-grade subtitle cue alignment, ASS/SRT generation, and Windows-safe FFmpeg burn-in."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

_PAUSE_MAJOR = set("。！？!?")
_PAUSE_MINOR = set("，；、,;:")
_TRAILING_PUNCT_RE = re.compile(r"[，。！？；、,!?;:]+$")


def _split_long_clause(text: str, max_chars: int) -> list[str]:
    """Split an overly long clause cleanly without trailing single-character orphans."""
    cleaned = text.strip()
    if len(cleaned) <= max_chars:
        return [cleaned] if cleaned else []

    # Try balanced chunks around max_chars
    parts: list[str] = []
    pos = 0
    total = len(cleaned)
    while pos < total:
        remaining = total - pos
        if remaining <= max_chars:
            parts.append(cleaned[pos:].strip())
            break
        # Prefer splitting at whitespace if present near target width
        end = min(total, pos + max_chars)
        space_idx = cleaned.rfind(" ", pos + int(max_chars * 0.5), end + 1)
        if space_idx != -1:
            end = space_idx
        elif remaining - max_chars == 1 and max_chars > 4:
            # Avoid 1-char trailing orphan
            end -= 1
        chunk = cleaned[pos:end].strip()
        if chunk:
            parts.append(chunk)
        pos = end
        while pos < total and cleaned[pos] == " ":
            pos += 1
    return parts


def build_subtitle_cues(
    script: str,
    start_sec: float,
    duration_sec: float,
    max_chars: int = 16,
) -> list[dict[str, Any]]:
    """Segment narration script by punctuation and align cue timestamps across [start_sec, start_sec + duration_sec]."""
    raw = re.sub(r"\r\n?", "\n", (script or "").strip())
    if not raw:
        return []

    max_chars = max(6, int(max_chars))
    start_sec = max(0.0, float(start_sec))
    duration_sec = max(0.5, float(duration_sec))

    # Split preserving trailing punctuation to weight pauses
    tokens = re.findall(r"[^，。！？；、,!?;:\n]+(?:[，。！？；、,!?;:\n]+)?", raw)
    weighted_segments: list[tuple[str, float]] = []

    for tok in tokens:
        stripped = tok.strip()
        if not stripped:
            continue
        last_char = stripped[-1]
        pause_weight = 2.5 if last_char in _PAUSE_MAJOR else (1.2 if last_char in _PAUSE_MINOR else 0.4)
        body = _TRAILING_PUNCT_RE.sub("", stripped).strip()
        if not body:
            continue
        chunks = _split_long_clause(body, max_chars=max_chars)
        for idx, chunk in enumerate(chunks):
            chunk_clean = _TRAILING_PUNCT_RE.sub("", chunk).strip()
            if not chunk_clean:
                continue
            extra = pause_weight if idx == len(chunks) - 1 else 0.2
            weight = max(2.0, float(len(chunk_clean)) + extra)
            weighted_segments.append((chunk_clean, weight))

    if not weighted_segments:
        clean_fallback = _TRAILING_PUNCT_RE.sub("", raw).strip()
        if not clean_fallback:
            return []
        weighted_segments = [(clean_fallback, float(len(clean_fallback)))]

    total_weight = sum(w for _, w in weighted_segments) or 1.0
    cues: list[dict[str, Any]] = []
    cursor = start_sec
    end_limit = start_sec + duration_sec

    for idx, (text, weight) in enumerate(weighted_segments):
        if idx == len(weighted_segments) - 1:
            seg_end = end_limit
        else:
            seg_dur = duration_sec * (weight / total_weight)
            seg_end = min(end_limit, cursor + max(0.45, seg_dur))
        cues.append(
            {
                "start": round(cursor, 3),
                "end": round(max(cursor + 0.35, seg_end), 3),
                "text": text,
            }
        )
        cursor = cues[-1]["end"]

    # Ensure last cue fits cleanly without exceeding end_limit unduly
    if cues and cues[-1]["end"] > end_limit + 0.05:
        scale = duration_sec / max(0.5, cues[-1]["end"] - start_sec)
        for c in cues:
            c["start"] = round(start_sec + (c["start"] - start_sec) * scale, 3)
            c["end"] = round(start_sec + (c["end"] - start_sec) * scale, 3)

    return cues


def _fmt_ass_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    total_cs = int(round(seconds * 100))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _fmt_srt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    total_ms = int(round(seconds * 1000))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _default_cjk_font() -> str:
    return "Microsoft YaHei" if os.name == "nt" else "Noto Sans CJK SC"


def _resolve_style_spec(style: str, width: int, height: int) -> dict[str, Any]:
    w = max(360, int(width or 1280))
    h = max(360, int(height or 720))
    is_portrait = h > w
    base_dim = w if is_portrait else h

    norm_style = (style or "minimal_luxury").strip().lower()
    if norm_style not in {"minimal_luxury", "ecom_impact", "cinema_sub"}:
        norm_style = "minimal_luxury"

    font_name = _default_cjk_font()
    margin_v = max(56, int(round(h * (0.11 if is_portrait else 0.085))))
    margin_lr = max(36, int(round(w * 0.06)))

    if norm_style == "ecom_impact":
        font_size = max(28, int(round(base_dim * (0.052 if is_portrait else 0.064))))
        return {
            "name": "ecom_impact",
            "font": font_name,
            "font_size": font_size,
            "primary_colour": "&H00FFFFFF",
            "outline_colour": "&H90000000",
            "back_colour": "&H90000000",
            "bold": -1,
            "spacing": 1.2,
            "border_style": 3,
            "outline": 10,
            "shadow": 0,
            "margin_v": margin_v,
            "margin_lr": margin_lr,
            "fade": r"{\fad(120,120)}",
        }

    if norm_style == "cinema_sub":
        font_size = max(22, int(round(base_dim * (0.036 if is_portrait else 0.044))))
        return {
            "name": "cinema_sub",
            "font": font_name,
            "font_size": font_size,
            "primary_colour": "&H00EBF2F7",
            "outline_colour": "&H66101418",
            "back_colour": "&H55000000",
            "bold": 0,
            "spacing": 3.5,
            "border_style": 1,
            "outline": 1.4,
            "shadow": 1.6,
            "margin_v": max(48, int(round(h * 0.075))),
            "margin_lr": margin_lr,
            "fade": r"{\fad(260,260)}",
        }

    # minimal_luxury (default commercial luxury ad style)
    font_size = max(24, int(round(base_dim * (0.042 if is_portrait else 0.052))))
    return {
        "name": "minimal_luxury",
        "font": font_name,
        "font_size": font_size,
        "primary_colour": "&H00FFFFFF",
        "outline_colour": "&H7012161A",
        "back_colour": "&H50000000",
        "bold": 0,
        "spacing": 2.5,
        "border_style": 1,
        "outline": 1.6,
        "shadow": 1.8,
        "margin_v": margin_v,
        "margin_lr": margin_lr,
        "fade": r"{\fad(200,200)}",
    }


def generate_subtitle_files(
    cues: list[dict[str, Any]],
    width: int,
    height: int,
    style: str,
    output_ass: Path,
    output_srt: Path | None = None,
) -> dict[str, str]:
    """Generate utf-8-sig commercial .ass (and optional .srt) subtitle files."""
    if not cues:
        raise ValueError("cues 不能为空，无法生成字幕文件")

    res_x = max(360, int(width or 1280))
    res_y = max(360, int(height or 720))
    spec = _resolve_style_spec(style=style, width=res_x, height=res_y)

    ass_lines = [
        "[Script Info]",
        "Title: Design Studio Commercial Subtitles",
        "ScriptType: v4.00+",
        f"PlayResX: {res_x}",
        f"PlayResY: {res_y}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        (
            f"Style: Default,{spec['font']},{spec['font_size']},"
            f"{spec['primary_colour']},&H000000FF,{spec['outline_colour']},{spec['back_colour']},"
            f"{spec['bold']},0,0,0,100,100,{spec['spacing']},0,"
            f"{spec['border_style']},{spec['outline']},{spec['shadow']},2,"
            f"{spec['margin_lr']},{spec['margin_lr']},{spec['margin_v']},1"
        ),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    for cue in cues:
        st = _fmt_ass_time(float(cue["start"]))
        et = _fmt_ass_time(float(cue["end"]))
        text = str(cue["text"]).replace("\n", r"\N")
        ass_lines.append(f"Dialogue: 0,{st},{et},Default,,0,0,0,,{spec['fade']}{text}")

    ass_target = Path(output_ass)
    ass_target.parent.mkdir(parents=True, exist_ok=True)
    ass_target.write_text("\n".join(ass_lines) + "\n", encoding="utf-8-sig")

    result: dict[str, str] = {"ass": str(ass_target), "style": spec["name"]}

    if output_srt is not None:
        srt_lines: list[str] = []
        for idx, cue in enumerate(cues, start=1):
            st = _fmt_srt_time(float(cue["start"]))
            et = _fmt_srt_time(float(cue["end"]))
            srt_lines.extend([str(idx), f"{st} --> {et}", str(cue["text"]), ""])
        srt_target = Path(output_srt)
        srt_target.parent.mkdir(parents=True, exist_ok=True)
        srt_target.write_text("\n".join(srt_lines), encoding="utf-8-sig")
        result["srt"] = str(srt_target)

    return result


def burn_subtitles_to_video(
    video_path: Path,
    ass_path: Path,
    output_path: Path,
) -> Path:
    """Burn ASS subtitles onto MP4 safely via an ASCII temp working directory."""
    src_video = Path(video_path)
    src_ass = Path(ass_path)
    target = Path(output_path)

    if not src_video.exists() or not src_video.is_file():
        raise FileNotFoundError(f"待加字幕视频不存在：{src_video}")
    if not src_ass.exists() or not src_ass.is_file():
        raise FileNotFoundError(f"ASS 字幕文件不存在：{src_ass}")

    with tempfile.TemporaryDirectory(prefix="dse_sub_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        tmp_in = tmp_root / "in.mp4"
        tmp_sub = tmp_root / "sub.ass"
        tmp_out = tmp_root / "out.mp4"

        shutil.copy2(src_video, tmp_in)
        shutil.copy2(src_ass, tmp_sub)

        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            "in.mp4",
            "-vf",
            "ass=sub.ass",
            "-c:v",
            "libx264",
            "-crf",
            "18",
            "-preset",
            "medium",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            "out.mp4",
        ]
        proc = subprocess.run(
            cmd,
            cwd=str(tmp_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0 or not tmp_out.exists() or tmp_out.stat().st_size < 1024:
            raise RuntimeError(f"FFmpeg 字幕烧录失败：{proc.stderr[-800:]}")

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(tmp_out.read_bytes())
        return target


def extract_video_frame(video_path: Path, time_sec: float, output_png: Path) -> Path:
    """Extract a high-resolution PNG frame at time_sec safely via an ASCII temp directory."""
    src_video = Path(video_path)
    target = Path(output_png)
    if not src_video.exists():
        raise FileNotFoundError(f"视频文件不存在：{src_video}")

    with tempfile.TemporaryDirectory(prefix="dse_frame_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        tmp_in = tmp_root / "in.mp4"
        tmp_png = tmp_root / "frame.png"
        shutil.copy2(src_video, tmp_in)

        proc = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-ss",
                f"{max(0.0, float(time_sec)):.3f}",
                "-i",
                "in.mp4",
                "-frames:v",
                "1",
                "frame.png",
            ],
            cwd=str(tmp_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0 or not tmp_png.exists() or tmp_png.stat().st_size < 1024:
            raise RuntimeError(f"FFmpeg 抽帧失败：{proc.stderr[-600:]}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(tmp_png.read_bytes())
        return target
