"""P0 Phase end-to-end verification: MiniMax image-01 T2I & 3 atomic image ops."""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.config import settings
from core.database import create_task, get_task, init_db
from core.orchestrator import TaskOrchestrator
from core.server import app
from providers.image_provider import generate_background_image


def _make_watermarked_copy(src: Path, dst: Path) -> Path:
    """Create a test image with an obvious bottom-right corner watermark."""
    with Image.open(src) as im:
        rgb = im.convert("RGB")
        draw = ImageDraw.Draw(rgb)
        w, h = rgb.size
        box_x1, box_y1 = int(w * 0.62), int(h * 0.88)
        box_x2, box_y2 = int(w * 0.96), int(h * 0.96)
        draw.rectangle([box_x1, box_y1, box_x2, box_y2], fill=(220, 38, 38))
        try:
            font = ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc", size=44)
        except Exception:
            font = ImageFont.load_default()
        draw.text((box_x1 + 24, box_y1 + 24), "SAMPLE WATERMARK", fill=(255, 255, 255), font=font)
        rgb.save(dst, format="PNG")
    return dst


def _make_studio_product_photo(dst: Path) -> Path:
    """Create a solid-background product photo to verify cutout + 1200x1200 whitebg."""
    img = Image.new("RGB", (900, 900), (225, 210, 192))
    draw = ImageDraw.Draw(img)
    # Soft studio floor gradient
    draw.rectangle([0, 620, 900, 900], fill=(198, 180, 160))
    # Distinct dark navy thermos bottle in center
    draw.rounded_rectangle([320, 180, 580, 740], radius=54, fill=(24, 38, 64))
    draw.rounded_rectangle([356, 120, 544, 196], radius=24, fill=(203, 213, 225))
    draw.rectangle([320, 310, 580, 344], fill=(217, 119, 6))
    img.save(dst, format="PNG")
    return dst


async def run_tests() -> None:
    await init_db()

    # 1. Verify GET /presets returns all 11 presets
    client = TestClient(app)
    resp = client.get("/presets")
    assert resp.status_code == 200
    presets = resp.json()["presets"]
    ids = sorted(p["id"] for p in presets)
    for required_id in ("img_cutout_whitebg", "img_smart_crop", "img_remove_watermark"):
        assert required_id in ids, f"Missing preset: {required_id}"
    assert len(ids) == 11, f"Expected 11 presets, got {len(ids)}: {ids}"
    print(f"[1/5] GET /presets 验证通过：共 {len(ids)} 个预设 -> {ids}", flush=True)

    orch = TaskOrchestrator()

    # 2. Test img_smart_crop (1:1)
    print("[2/5] 实测 img_smart_crop（主体识别 + 1:1 裁剪）...", flush=True)
    crop_src = settings.outputs_dir / "preview_ecom_detail_01.png"
    assert crop_src.exists(), f"Missing {crop_src}"
    tid_crop = f"task_{uuid.uuid4().hex[:12]}"
    await create_task(tid_crop, "img_smart_crop", "裁剪成 1:1 比例方图", files=[str(crop_src)])
    await orch.execute_task(tid_crop, "裁剪成 1:1 比例方图", files=[str(crop_src)])
    st_crop = await get_task(tid_crop)
    assert st_crop and st_crop["status"] == "done", f"smart_crop failed: {st_crop}"
    crop_out = Path(st_crop["output_file"])
    with Image.open(crop_out) as im:
        crop_dims = im.size
    assert crop_dims[0] == crop_dims[1], f"Expected 1:1 square, got {crop_dims}"
    print(f"      -> 输出: {crop_out} ({crop_out.stat().st_size}B, dims={crop_dims})", flush=True)
    print(f"      -> 报告: {st_crop['critic_report']}", flush=True)

    # 3. Test img_remove_watermark
    print("[3/5] 实测 img_remove_watermark（右下角水印自动定位 + OpenCV Telea 擦除）...", flush=True)
    wm_src = _make_watermarked_copy(
        settings.outputs_dir / "preview_info_card_01.png",
        settings.outputs_dir / "p0_watermarked_input.png",
    )
    tid_wm = f"task_{uuid.uuid4().hex[:12]}"
    await create_task(tid_wm, "img_remove_watermark", "去除右下角红色水印框及文字", files=[str(wm_src)])
    await orch.execute_task(tid_wm, "去除右下角红色水印框及文字", files=[str(wm_src)])
    st_wm = await get_task(tid_wm)
    assert st_wm and st_wm["status"] == "done", f"remove_watermark failed: {st_wm}"
    wm_out = Path(st_wm["output_file"])
    assert wm_out.exists() and wm_out.stat().st_size > 20 * 1024
    assert (st_wm["design"] or {}).get("erased_count", 0) >= 1, f"VLM did not detect watermark: {st_wm}"
    print(f"      -> 原图(含水印): {wm_src}", flush=True)
    print(f"      -> 输出(去水印): {wm_out} ({wm_out.stat().st_size}B)", flush=True)
    print(f"      -> 报告: {st_wm['critic_report']}", flush=True)

    # 4. Test img_cutout_whitebg
    print("[4/5] 实测 img_cutout_whitebg（商品抠图 + 1200x1200 商业白底精修）...", flush=True)
    prod_src = _make_studio_product_photo(settings.outputs_dir / "p0_product_input.png")
    tid_cut = f"task_{uuid.uuid4().hex[:12]}"
    await create_task(tid_cut, "img_cutout_whitebg", "商品抠图并生成纯白底图", files=[str(prod_src)])
    await orch.execute_task(tid_cut, "商品抠图并生成纯白底图", files=[str(prod_src)])
    st_cut = await get_task(tid_cut)
    assert st_cut and st_cut["status"] == "done", f"cutout_whitebg failed: {st_cut}"
    cut_out = Path(st_cut["output_file"])
    with Image.open(cut_out) as im:
        cut_dims = im.size
    assert cut_dims == (1200, 1200), f"Expected (1200, 1200), got {cut_dims}"
    design_cut = st_cut["design"] or {}
    assert Path(design_cut["cutout_path"]).exists() and Path(design_cut["whitebg_path"]).exists()
    print(f"      -> 透明底图: {design_cut['cutout_path']}", flush=True)
    print(f"      -> 白底精修: {cut_out} ({cut_out.stat().st_size}B, dims={cut_dims})", flush=True)
    print(f"      -> 报告: {st_cut['critic_report']}", flush=True)

    # 5. Test real MiniMax image-01 generation with USE_MOCK_IMAGE=false
    print(f"[5/5] 实测 MiniMax 真实生图接口 (provider={settings.image_provider}, model={settings.image_model}, mock={settings.use_mock_image})...", flush=True)
    bg_out = settings.outputs_dir / "p0_minimax_image01_bg.png"
    bg_out.unlink(missing_ok=True)
    res_bg = await generate_background_image(
        prompt="minimalist warm terracotta architectural light and soft stone texture",
        width=900,
        height=1200,
        output_path=bg_out,
    )
    assert res_bg.exists() and res_bg.stat().st_size > 20 * 1024
    with Image.open(res_bg) as im:
        bg_dims = im.size
    print(f"      -> 实景底图: {res_bg} ({res_bg.stat().st_size}B, dims={bg_dims})", flush=True)
    print("\nALL_P0_ATOMIC_AND_T2I_TESTS_PASSED", flush=True)


if __name__ == "__main__":
    asyncio.run(run_tests())
