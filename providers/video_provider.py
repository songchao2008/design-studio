"""Video generation provider adapter (MiniMax Hailuo async API + OpenCV Ken Burns fallback)."""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import tempfile
from pathlib import Path
from typing import Any

import cv2
import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from core.config import settings

logger = logging.getLogger(__name__)


def _encode_first_frame_data_url(image_path: Path, max_edge: int = 1280) -> str:
    """Encode local first-frame image into a compact JPEG data URL for I2V APIs."""
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        if max(rgb.size) > max_edge:
            rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=88, optimize=True)
        raw = buf.getvalue()
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _build_default_backdrop(width: int = 1280, height: int = 720) -> Image.Image:
    """Create a warm cinematic gradient backdrop when no first_frame_path is available."""
    base = Image.new("RGB", (width, height), (14, 24, 34))
    draw = ImageDraw.Draw(base)
    for y in range(height):
        ratio = y / max(1, height - 1)
        r = int(14 * (1 - ratio) + 28 * ratio)
        g = int(28 * (1 - ratio) + 52 * ratio)
        b = int(34 * (1 - ratio) + 46 * ratio)
        draw.line([(0, y), (width, y)], fill=(r, g, b))

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.ellipse([int(width * 0.55), int(-height * 0.15), int(width * 1.15), int(height * 0.65)], fill=(56, 189, 248, 80))
    odraw.ellipse([int(-width * 0.15), int(height * 0.45), int(width * 0.45), int(height * 1.15)], fill=(16, 185, 129, 60))
    overlay = overlay.filter(ImageFilter.GaussianBlur(radius=60))
    composed = Image.alpha_composite(base.convert("RGBA"), overlay)
    return composed.convert("RGB")


def _render_ken_burns_mp4(
    first_frame_path: Path | None,
    output_path: Path,
    duration_sec: int = 4,
    fps: int = 24,
) -> Path:
    """Synthesize a smooth zoom-in Ken Burns .mp4 clip safely via ASCII temp path."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    if first_frame_path and Path(first_frame_path).exists():
        with Image.open(first_frame_path) as src:
            rgb = src.convert("RGB")
            src_w, src_h = rgb.size
            if src_w >= src_h:
                out_w, out_h = 1280, 720
            else:
                out_w, out_h = 720, 1280
            # Fit & overscale source slightly for crisp Ken Burns headroom
            scale_factor = max((out_w * 1.25) / max(1, src_w), (out_h * 1.25) / max(1, src_h))
            canvas_img = rgb.resize(
                (max(out_w, int(src_w * scale_factor)), max(out_h, int(src_h * scale_factor))),
                Image.Resampling.LANCZOS,
            )
    else:
        out_w, out_h = 1280, 720
        canvas_img = _build_default_backdrop(int(out_w * 1.25), int(out_h * 1.25))

    src_arr = cv2.cvtColor(np.array(canvas_img), cv2.COLOR_RGB2BGR)
    full_h, full_w = src_arr.shape[:2]
    total_frames = max(24, int(duration_sec * fps))

    # cv2.VideoWriter cannot write directly to non-ASCII Windows paths cleanly
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
        tmp_path = Path(tmp.name)

    try:
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        writer = cv2.VideoWriter(str(tmp_path), fourcc, float(fps), (out_w, out_h))
        if not writer.isOpened():
            raise RuntimeError("OpenCV VideoWriter 无法打开 mp4v 编码器")

        try:
            for frame_idx in range(total_frames):
                progress = frame_idx / max(1, total_frames - 1)
                # Ease-in-out progress for cinematic push-in
                smooth = 0.5 - 0.5 * np.cos(np.pi * progress)
                zoom = 1.0 + 0.14 * float(smooth)

                crop_w = min(full_w, max(out_w, int(out_w * 1.18 / zoom)))
                crop_h = min(full_h, max(out_h, int(crop_w * (out_h / out_w))))
                if crop_h > full_h:
                    crop_h = full_h
                    crop_w = min(full_w, int(crop_h * (out_w / out_h)))

                max_dx = max(0, full_w - crop_w)
                max_dy = max(0, full_h - crop_h)
                # Subtle diagonal drift + zoom center
                x0 = int(max_dx * (0.45 + 0.10 * smooth))
                y0 = int(max_dy * (0.50 - 0.06 * smooth))
                patch = src_arr[y0 : y0 + crop_h, x0 : x0 + crop_w]
                resized = cv2.resize(patch, (out_w, out_h), interpolation=cv2.INTER_LINEAR)
                writer.write(resized)
        finally:
            writer.release()

        raw_bytes = tmp_path.read_bytes()
        if len(raw_bytes) < 1024:
            raise RuntimeError("生成的 Ken Burns 视频字节过小")
        target.write_bytes(raw_bytes)
        return target
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


async def _call_minimax_video_api(
    prompt: str,
    output_path: Path,
    first_frame_path: Path | None = None,
    duration: int = 6,
) -> dict[str, Any]:
    """Call MiniMax async video_generation API, poll status, retrieve file URL, and download MP4."""
    base_url = settings.video_base_url.rstrip("/")
    api_key = settings.video_api_key
    model = settings.video_model
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    payload: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
    }
    if "hailuo" in model.lower():
        payload["duration"] = int(duration)
        payload["resolution"] = "768P"

    if first_frame_path and Path(first_frame_path).exists():
        payload["first_frame_image"] = _encode_first_frame_data_url(Path(first_frame_path))

    async with httpx.AsyncClient(timeout=60.0) as client:
        submit_resp = await client.post(
            f"{base_url}/video_generation",
            headers=headers,
            json=payload,
        )
        submit_data = submit_resp.json()
        base_resp = submit_data.get("base_resp") or {}
        if submit_resp.status_code >= 400 or (base_resp.get("status_code", 0) != 0):
            err_msg = base_resp.get("status_msg") or submit_resp.text[:300]
            raise RuntimeError(f"MiniMax video_generation 提交失败 (code={base_resp.get('status_code', submit_resp.status_code)}): {err_msg}")

        remote_task_id = submit_data.get("task_id")
        if not remote_task_id:
            raise RuntimeError(f"MiniMax video_generation 未返回 task_id: {submit_data}")

        # Poll up to ~240s (48 x 5s)
        file_id = ""
        for _ in range(48):
            await asyncio.sleep(5.0)
            q_resp = await client.get(
                f"{base_url}/query/video_generation",
                headers={"Authorization": f"Bearer {api_key}"},
                params={"task_id": remote_task_id},
            )
            q_data = q_resp.json()
            q_base = q_data.get("base_resp") or {}
            if q_base.get("status_code", 0) != 0:
                raise RuntimeError(f"MiniMax query/video_generation 失败: {q_base.get('status_msg') or q_data}")

            status = str(q_data.get("status") or "").strip()
            if status.lower() == "success":
                file_id = str(q_data.get("file_id") or "")
                break
            if status.lower() in {"fail", "failed", "error"}:
                raise RuntimeError(f"MiniMax 视频生成任务失败: {q_data}")

        if not file_id:
            raise TimeoutError(f"MiniMax 视频生成轮询超时 (task_id={remote_task_id})")

        r_resp = await client.get(
            f"{base_url}/files/retrieve",
            headers={"Authorization": f"Bearer {api_key}"},
            params={"file_id": file_id},
        )
        r_data = r_resp.json()
        download_url = (r_data.get("file") or {}).get("download_url")
        if not download_url:
            raise RuntimeError(f"MiniMax files/retrieve 未返回 download_url: {r_data}")

        mp4_resp = await client.get(download_url, timeout=120.0)
        mp4_resp.raise_for_status()
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(mp4_resp.content)

    return {
        "output_path": str(output_path),
        "used_mock": False,
        "provider": "minimax",
        "model": model,
        "remote_task_id": remote_task_id,
        "file_id": file_id,
        "fallback_reason": "",
    }


async def generate_video_clip(
    prompt: str,
    output_path: Path,
    first_frame_path: Path | None = None,
    duration: int = 6,
) -> dict[str, Any]:
    """Generate an MP4 clip via real video API or resilient Ken Burns OpenCV fallback."""
    target = Path(output_path)

    if settings.use_mock_video or settings.video_provider == "mock":
        reason = "配置启用了 USE_MOCK_VIDEO=true 或 VIDEO_PROVIDER=mock"
        _render_ken_burns_mp4(first_frame_path, target, duration_sec=4, fps=24)
        return {
            "output_path": str(target),
            "used_mock": True,
            "provider": "opencv_ken_burns",
            "model": settings.video_model,
            "fallback_reason": reason,
        }

    if not settings.video_api_key:
        reason = "未配置 VIDEO_API_KEY / LLM_API_KEY，自动降级本地 Ken Burns 动画"
        _render_ken_burns_mp4(first_frame_path, target, duration_sec=4, fps=24)
        return {
            "output_path": str(target),
            "used_mock": True,
            "provider": "opencv_ken_burns",
            "model": settings.video_model,
            "fallback_reason": reason,
        }

    try:
        if settings.video_provider == "minimax":
            return await _call_minimax_video_api(
                prompt=prompt,
                output_path=target,
                first_frame_path=first_frame_path,
                duration=duration,
            )
        raise ValueError(f"不支持的视频供应商: {settings.video_provider}")
    except Exception as exc:
        reason = f"真实视频接口不可用或配额受限，已自动降级为本地推镜动画：{exc}"
        logger.warning(reason)
        _render_ken_burns_mp4(first_frame_path, target, duration_sec=4, fps=24)
        return {
            "output_path": str(target),
            "used_mock": True,
            "provider": "opencv_ken_burns",
            "model": settings.video_model,
            "fallback_reason": reason,
        }
