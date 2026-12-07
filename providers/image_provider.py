"""Image provider adapter for real T2I generation (MiniMax/OpenAI) and atomic image ops."""

from __future__ import annotations

import base64
import io
import logging
from pathlib import Path
from typing import Any

import cv2
import httpx
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from core.config import settings


logger = logging.getLogger(__name__)


def _hex_to_rgb(hex_color: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    """Convert a #RRGGBB hex string into an RGB tuple."""
    if not hex_color or not isinstance(hex_color, str):
        return fallback
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) == 6:
        try:
            return (
                int(cleaned[0:2], 16),
                int(cleaned[2:4], 16),
                int(cleaned[4:6], 16),
            )
        except ValueError:
            return fallback
    return fallback


def _infer_aspect_ratio(width: int, height: int) -> str:
    """Map canvas pixel dimensions to the closest standard aspect_ratio string."""
    if width <= 0 or height <= 0:
        return "3:4"
    ratio = width / height
    candidates: list[tuple[str, float]] = [
        ("1:1", 1.0),
        ("3:4", 3 / 4),
        ("4:3", 4 / 3),
        ("9:16", 9 / 16),
        ("16:9", 16 / 9),
        ("21:9", 21 / 9),
    ]
    return min(candidates, key=lambda item: abs(item[1] - ratio))[0]


def _render_mock_background(
    target: Path,
    width: int,
    height: int,
    theme: dict[str, Any] | None = None,
) -> Path:
    """Create a soft ambient gradient texture PNG with Pillow."""
    target.parent.mkdir(parents=True, exist_ok=True)
    theme = theme or {}
    is_dark = bool(theme.get("is_dark", False))
    start_rgb = _hex_to_rgb(theme.get("bg_start", ""), (20, 26, 44) if is_dark else (255, 246, 238))
    end_rgb = _hex_to_rgb(theme.get("bg_end", ""), (34, 44, 72) if is_dark else (246, 230, 218))
    accent_rgb = _hex_to_rgb(theme.get("accent", ""), (56, 189, 248) if is_dark else (255, 92, 74))

    w = max(320, width // 2)
    h = max(320, height // 2)
    base = Image.new("RGBA", (w, h))
    draw = ImageDraw.Draw(base)

    for y in range(h):
        ratio = y / max(1, h - 1)
        r = int(start_rgb[0] * (1 - ratio) + end_rgb[0] * ratio)
        g = int(start_rgb[1] * (1 - ratio) + end_rgb[1] * ratio)
        b = int(start_rgb[2] * (1 - ratio) + end_rgb[2] * ratio)
        draw.line([(0, y), (w, y)], fill=(r, g, b, 255))

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.ellipse(
        [int(w * 0.45), int(-h * 0.12), int(w * 1.18), int(h * 0.48)],
        fill=(*accent_rgb, 65),
    )
    odraw.ellipse(
        [int(-w * 0.25), int(h * 0.55), int(w * 0.55), int(h * 1.15)],
        fill=(*accent_rgb, 45),
    )
    overlay = overlay.filter(ImageFilter.GaussianBlur(radius=42))

    composed = Image.alpha_composite(base, overlay)
    composed.save(target, format="PNG")
    return target


def _fit_and_save_background(raw_bytes: bytes, target: Path, width: int, height: int) -> Path:
    """Decode remote bytes, center-crop to target aspect ratio, resize cleanly, and save PNG."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(io.BytesIO(raw_bytes)) as img:
        rgba = img.convert("RGBA")
        src_w, src_h = rgba.size
        target_ratio = width / max(1, height)
        src_ratio = src_w / max(1, src_h)

        if abs(src_ratio - target_ratio) > 0.02:
            if src_ratio > target_ratio:
                crop_h = src_h
                crop_w = int(round(src_h * target_ratio))
                left = max(0, (src_w - crop_w) // 2)
                rgba = rgba.crop((left, 0, left + crop_w, crop_h))
            else:
                crop_w = src_w
                crop_h = int(round(src_w / target_ratio))
                top = max(0, (src_h - crop_h) // 2)
                rgba = rgba.crop((0, top, crop_w, top + crop_h))

        # Keep up to 2x canvas resolution for crisp HTML embedding without bloated base64
        max_w, max_h = max(width, width * 2), max(height, height * 2)
        if rgba.width > max_w or rgba.height > max_h:
            rgba = rgba.resize((max_w, max_h), Image.Resampling.LANCZOS)
        elif rgba.width < width or rgba.height < height:
            rgba = rgba.resize((width, height), Image.Resampling.LANCZOS)

        rgba.save(target, format="PNG")
    return target


def _sanitize_bg_prompt(prompt: str) -> str:
    """Ensure text-free commercial background instruction suffix is present."""
    clean = (prompt or "minimalist commercial studio lighting background").strip()
    suffix = "no text, no watermark, clean commercial background, high resolution"
    if "no text" not in clean.lower():
        clean = f"{clean}, {suffix}"
    return clean


async def generate_background_image(
    prompt: str,
    width: int,
    height: int,
    output_path: str | Path,
    theme: dict[str, Any] | None = None,
) -> Path:
    """Generate a text-free commercial background via MiniMax / OpenAI API or Pillow fallback."""
    target = Path(output_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    provider = settings.image_provider
    if (
        settings.use_mock_image
        or provider == "mock"
        or not settings.image_api_key
        or not settings.image_base_url
    ):
        return _render_mock_background(target, width, height, theme)

    safe_prompt = _sanitize_bg_prompt(prompt)
    aspect_ratio = _infer_aspect_ratio(width, height)
    base_url = settings.image_base_url.rstrip("/")
    headers = {
        "Authorization": f"Bearer {settings.image_api_key}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            raw_bytes: bytes | None = None

            if provider == "minimax":
                model_name = settings.image_model or "image-01"
                if model_name.lower().startswith("minimax-h3"):
                    resp = await client.post(
                        f"{base_url}/images/generations",
                        headers=headers,
                        json={
                            "model": model_name,
                            "prompt": safe_prompt,
                            "aspect_ratio": aspect_ratio,
                            "area": settings.image_area or "2K",
                            "n": 1,
                            "response_format": "url",
                        },
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    if payload.get("base_resp", {}).get("status_code", 0) not in (0, None):
                        raise RuntimeError(f"MiniMax H3 生图返回错误：{payload['base_resp']}")
                    items = payload.get("data") or []
                    if not items:
                        raise RuntimeError(f"MiniMax H3 响应为空：{payload}")
                    first = items[0]
                    if first.get("b64_json"):
                        raw_bytes = base64.b64decode(first["b64_json"])
                    elif first.get("url"):
                        dl = await client.get(first["url"])
                        dl.raise_for_status()
                        raw_bytes = dl.content
                else:
                    resp = await client.post(
                        f"{base_url}/image_generation",
                        headers=headers,
                        json={
                            "model": model_name,
                            "prompt": safe_prompt,
                            "aspect_ratio": aspect_ratio,
                            "response_format": "url",
                            "n": 1,
                        },
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    if payload.get("base_resp", {}).get("status_code", 0) not in (0, None):
                        raise RuntimeError(f"MiniMax image-01 生图返回错误：{payload['base_resp']}")
                    data_obj = payload.get("data") or {}
                    urls = data_obj.get("image_urls") or []
                    b64s = data_obj.get("image_base64") or []
                    if b64s:
                        raw_bytes = base64.b64decode(b64s[0])
                    elif urls:
                        dl = await client.get(urls[0])
                        dl.raise_for_status()
                        raw_bytes = dl.content

            elif provider == "openai":
                resp = await client.post(
                    f"{base_url}/images/generations",
                    headers=headers,
                    json={
                        "model": settings.image_model or "dall-e-3",
                        "prompt": safe_prompt,
                        "n": 1,
                        "response_format": "url",
                    },
                )
                resp.raise_for_status()
                payload = resp.json()
                items = payload.get("data") or []
                if items:
                    first = items[0]
                    if first.get("b64_json"):
                        raw_bytes = base64.b64decode(first["b64_json"])
                    elif first.get("url"):
                        dl = await client.get(first["url"])
                        dl.raise_for_status()
                        raw_bytes = dl.content
            else:
                raise ValueError(f"不支持的 IMAGE_PROVIDER: {provider}")

            if not raw_bytes:
                raise RuntimeError("生图接口未返回有效图片数据")

        return _fit_and_save_background(raw_bytes, target, width, height)
    except Exception as exc:
        logger.warning("真实生图调用失败，自动回退至 Pillow 渐变底图: %s", exc)
        return _render_mock_background(target, width, height, theme)


def _grabcut_cutout(rgba: Image.Image) -> Image.Image:
    """Fallback subject cutout using OpenCV GrabCut + morphological alpha smoothing."""
    alpha_arr = np.array(rgba.getchannel("A"))
    # If image already carries genuine transparency (>8% transparent border/pixels), keep it
    if float((alpha_arr < 20).mean()) > 0.08:
        return rgba

    rgb = np.array(rgba.convert("RGB"))
    h, w = rgb.shape[:2]
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)

    mask = np.zeros((h, w), np.uint8)
    bg_model = np.zeros((1, 65), np.float64)
    fg_model = np.zeros((1, 65), np.float64)

    margin_x = max(8, int(w * 0.06))
    margin_y = max(8, int(h * 0.06))
    rect = (margin_x, margin_y, max(10, w - 2 * margin_x), max(10, h - 2 * margin_y))

    cv2.grabCut(bgr, mask, rect, bg_model, fg_model, 5, cv2.GC_INIT_WITH_RECT)
    fg_mask = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)

    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    fg_mask = cv2.morphologyEx(fg_mask, cv2.MORPH_OPEN, kernel, iterations=1)
    fg_mask = cv2.morphologyEx(fg_mask, cv2.MORPH_CLOSE, kernel, iterations=2)
    fg_mask = cv2.GaussianBlur(fg_mask, (5, 5), 0)

    out = rgba.copy()
    out.putalpha(Image.fromarray(fg_mask, mode="L"))
    return out


def cutout_and_whitebg(
    input_path: str | Path,
    output_dir: str | Path,
    white_bg: bool = True,
    padding_ratio: float = 0.12,
) -> dict[str, Any]:
    """Cut out foreground subject (rembg with GrabCut fallback) and compose commercial 1200x1200 whitebg."""
    src = Path(input_path).resolve()
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"输入图片不存在：{src}")

    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    cutout_path = out_dir / "cutout.png"
    whitebg_path = out_dir / "whitebg.png"

    method = "rembg"
    cutout_img: Image.Image | None = None

    try:
        from rembg import new_session, remove as rembg_remove  # type: ignore[import-not-found]

        session = new_session("u2netp")
        cutout_bytes = rembg_remove(src.read_bytes(), session=session)
        cutout_img = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
    except Exception as exc:
        logger.warning("rembg 抠图不可用或失败，自动降级为 OpenCV GrabCut/Alpha 抠图: %s", exc)
        method = "grabcut_fallback"
        with Image.open(src) as orig:
            cutout_img = _grabcut_cutout(orig.convert("RGBA"))

    assert cutout_img is not None
    bbox = cutout_img.getchannel("A").getbbox()
    if bbox:
        cutout_img = cutout_img.crop(bbox)
    cutout_img.save(cutout_path, format="PNG")

    result: dict[str, Any] = {
        "cutout_path": str(cutout_path),
        "whitebg_path": None,
        "output_file": str(cutout_path),
        "method": method,
    }

    if white_bg:
        canvas_size = 1200
        pad = max(0.04, min(0.30, float(padding_ratio)))
        max_side = int(round(canvas_size * (1.0 - 2.0 * pad)))

        subject = cutout_img.copy()
        subject.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        sw, sh = subject.size

        paste_x = (canvas_size - sw) // 2
        paste_y = int(round((canvas_size - sh) * 0.47))

        canvas = Image.new("RGBA", (canvas_size, canvas_size), (255, 255, 255, 255))

        # Ground contact ellipse shadow
        shadow_layer = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
        sdraw = ImageDraw.Draw(shadow_layer)
        shadow_w = max(80, int(sw * 0.82))
        shadow_h = max(24, int(sh * 0.09))
        sx0 = (canvas_size - shadow_w) // 2
        sy0 = min(canvas_size - shadow_h - 24, paste_y + sh - shadow_h // 2)
        sdraw.ellipse([sx0, sy0, sx0 + shadow_w, sy0 + shadow_h], fill=(15, 23, 42, 68))
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=22))
        canvas = Image.alpha_composite(canvas, shadow_layer)

        # Subtle soft drop shadow behind product silhouette
        alpha_mask = subject.getchannel("A")
        drop_shadow = Image.new("RGBA", subject.size, (15, 23, 42, 42))
        drop_shadow.putalpha(alpha_mask.point(lambda a: int(a * 0.25)))
        drop_layer = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
        drop_layer.paste(drop_shadow, (paste_x, paste_y + 12))
        drop_layer = drop_layer.filter(ImageFilter.GaussianBlur(radius=14))
        canvas = Image.alpha_composite(canvas, drop_layer)

        canvas.paste(subject, (paste_x, paste_y), subject)
        canvas.convert("RGB").save(whitebg_path, format="PNG")

        result["whitebg_path"] = str(whitebg_path)
        result["output_file"] = str(whitebg_path)

    return result


def _parse_ratio_tuple(target_ratio: str) -> tuple[float, float]:
    """Parse ratio string such as '1:1', '3:4', '16:9' into (rw, rh)."""
    cleaned = (target_ratio or "3:4").strip().replace("：", ":")
    if ":" in cleaned:
        parts = cleaned.split(":", 1)
        try:
            rw = float(parts[0])
            rh = float(parts[1])
            if rw > 0 and rh > 0:
                return rw, rh
        except ValueError:
            pass
    return 3.0, 4.0


def smart_crop(
    input_path: str | Path,
    target_ratio: str,
    output_path: str | Path,
    focus_box: dict[str, Any] | None = None,
) -> Path:
    """Losslessly crop input image to target_ratio anchored around VLM focus_box or center."""
    src = Path(input_path).resolve()
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"输入图片不存在：{src}")

    target = Path(output_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    rw, rh = _parse_ratio_tuple(target_ratio)
    desired_ratio = rw / rh

    with Image.open(src) as img:
        rgba = img.convert("RGBA")
        w, h = rgba.size
        src_ratio = w / max(1, h)

        if src_ratio > desired_ratio:
            crop_h = h
            crop_w = max(1, min(w, int(round(h * desired_ratio))))
        else:
            crop_w = w
            crop_h = max(1, min(h, int(round(w / desired_ratio))))

        cx, cy = w / 2.0, h / 2.0
        if isinstance(focus_box, dict):
            try:
                x1 = float(focus_box.get("x1", 0.2))
                y1 = float(focus_box.get("y1", 0.2))
                x2 = float(focus_box.get("x2", 0.8))
                y2 = float(focus_box.get("y2", 0.8))
                if 0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0:
                    cx = ((x1 + x2) / 2.0) * w
                    cy = ((y1 + y2) / 2.0) * h
            except (TypeError, ValueError):
                pass

        left = int(round(cx - crop_w / 2.0))
        top = int(round(cy - crop_h / 2.0))
        left = max(0, min(w - crop_w, left))
        top = max(0, min(h - crop_h, top))

        cropped = rgba.crop((left, top, left + crop_w, top + crop_h))
        cropped.save(target, format="PNG")

    return target


def remove_watermark(
    input_path: str | Path,
    boxes: list[dict[str, Any]],
    output_path: str | Path,
) -> Path:
    """Erase watermark/object regions using OpenCV Telea inpainting (Windows UTF-8 path safe)."""
    src = Path(input_path).resolve()
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"输入图片不存在：{src}")

    target = Path(output_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    with Image.open(src) as img:
        rgb = np.array(img.convert("RGB"))

    h, w = rgb.shape[:2]
    mask = np.zeros((h, w), dtype=np.uint8)

    valid_boxes = 0
    for box in boxes or []:
        if not isinstance(box, dict):
            continue
        try:
            x1 = max(0, min(w - 1, int(round(float(box["x1"]) * w))))
            y1 = max(0, min(h - 1, int(round(float(box["y1"]) * h))))
            x2 = max(0, min(w, int(round(float(box["x2"]) * w))))
            y2 = max(0, min(h, int(round(float(box["y2"]) * h))))
            if x2 > x1 and y2 > y1:
                mask[y1:y2, x1:x2] = 255
                valid_boxes += 1
        except (KeyError, TypeError, ValueError):
            continue

    if valid_boxes == 0:
        Image.fromarray(rgb, mode="RGB").save(target, format="PNG")
        return target

    # Dilate mask slightly to cover anti-aliased edges around text/watermarks
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    mask = cv2.dilate(mask, kernel, iterations=1)

    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    inpainted_bgr = cv2.inpaint(bgr, mask, inpaintRadius=6, flags=cv2.INPAINT_TELEA)
    inpainted_rgb = cv2.cvtColor(inpainted_bgr, cv2.COLOR_BGR2RGB)
    Image.fromarray(inpainted_rgb, mode="RGB").save(target, format="PNG")
    return target


class ImageProvider:
    """Adapter supporting real T2I generation, cutout/whitebg, and Mock Pillow assets."""

    async def generate_background(
        self,
        visual_prompt: str,
        width: int,
        height: int,
        output_dir: Path,
        task_id: str,
        theme: dict[str, Any] | None = None,
    ) -> Path | None:
        """Generate a text-free ambient background image into output_dir/{task_id}_bg.png."""
        output_dir.mkdir(parents=True, exist_ok=True)
        target = (output_dir / f"{task_id}_bg.png").resolve()
        return await generate_background_image(
            prompt=visual_prompt,
            width=width,
            height=height,
            output_path=target,
            theme=theme,
        )

    async def remove_background(
        self,
        image_path: str | Path,
        output_dir: Path,
        task_id: str,
    ) -> Path | None:
        """Prepare or cut out a user-provided product image."""
        src = Path(image_path).resolve()
        if not src.exists() or not src.is_file():
            return None

        output_dir.mkdir(parents=True, exist_ok=True)
        target = (output_dir / f"{task_id}_product.png").resolve()

        if settings.cutout_api_url and settings.image_api_key and not settings.use_mock_image:
            try:
                async with httpx.AsyncClient(timeout=60.0) as client:
                    with src.open("rb") as f:
                        resp = await client.post(
                            settings.cutout_api_url,
                            headers={"Authorization": f"Bearer {settings.image_api_key}"},
                            files={"image": (src.name, f, "image/png")},
                        )
                        resp.raise_for_status()
                        target.write_bytes(resp.content)
                        return target
            except Exception as exc:
                logger.warning("远程抠图服务失败，回退本地抠图：%s", exc)

        # Preserve already-transparent product PNGs or run local cutout
        with Image.open(src) as img:
            rgba = img.convert("RGBA")
            alpha_arr = np.array(rgba.getchannel("A"))
            if settings.use_mock_image or float((alpha_arr < 20).mean()) > 0.08:
                rgba.save(target, format="PNG")
                return target

        cutout_res = cutout_and_whitebg(src, output_dir / f"{task_id}_cutout_tmp", white_bg=False)
        cutout_file = Path(cutout_res["cutout_path"])
        target.write_bytes(cutout_file.read_bytes())
        return target
