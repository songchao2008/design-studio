"""End-to-end automated acceptance tests for P3 Dual-Mode Video Creation Engine."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import zipfile
from pathlib import Path

import cv2
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.config import settings
from core.database import get_task, init_db
from core.orchestrator import TaskOrchestrator
from core.server import app


async def _run_orchestrator_task(
    task_id: str,
    instruction: str,
    files: list[str] | None = None,
    is_revision: bool = False,
) -> dict:
    orchestrator = TaskOrchestrator()
    await orchestrator.execute_task(
        task_id=task_id,
        instruction=instruction,
        files=files or [],
        is_revision=is_revision,
    )
    task = await get_task(task_id)
    assert task is not None
    return task


def _verify_mp4_readable(mp4_path: Path) -> tuple[int, int, int]:
    """Verify MP4 is readable with OpenCV via ASCII temp copy on Windows."""
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        tmp_path.write_bytes(mp4_path.read_bytes())
        cap = cv2.VideoCapture(str(tmp_path))
        try:
            assert cap.isOpened(), f"OpenCV failed to open MP4: {mp4_path}"
            frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            ok, frame = cap.read()
            assert ok and frame is not None, "Failed to read first video frame"
            assert frame_count >= 24, f"Expected >= 24 frames, got {frame_count}"
            return frame_count, width, height
        finally:
            cap.release()
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def run_all_tests() -> None:
    asyncio.run(init_db())
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)

    from core import server as server_mod

    async def _noop_exec(*args, **kwargs):
        return None

    server_mod.orchestrator.execute_task = _noop_exec  # type: ignore[method-assign]

    with TestClient(app) as client:
        # 1. Verify /presets returns all 17 presets including the 2 new video presets
        resp = client.get("/presets")
        assert resp.status_code == 200, f"GET /presets failed: {resp.text}"
        presets = resp.json()["presets"]
        preset_map = {p["id"]: p for p in presets}
        print(f"[1/3] /presets count = {len(presets)}, ids = {sorted(preset_map)}")
        assert len(presets) == 17, f"Expected 17 presets, got {len(presets)}: {sorted(preset_map)}"
        assert preset_map["video_prompt_director"]["engine"] == "video"
        assert preset_map["video_product_ad"]["engine"] == "video"

        # 2. Test prompt_pack mode: video_prompt_director
        pp_prompt = "为一款东方草本气泡水策划 15 秒高端商业广告片，3 个镜头，适配 Veo 和可灵"
        create_pp = client.post(
            "/tasks",
            json={"preset_id": "video_prompt_director", "prompt": pp_prompt, "files": []},
        )
        assert create_pp.status_code == 200, create_pp.text
        pp_task_id = create_pp.json()["task_id"]

        pp_task = asyncio.run(_run_orchestrator_task(pp_task_id, pp_prompt))
        assert pp_task["status"] == "done", f"prompt_pack task failed: {pp_task.get('error')}"
        pp_design = pp_task["design"]
        assert pp_design["video_mode"] == "prompt_pack"
        assert len(pp_design.get("shots", [])) >= 3, f"Expected >= 3 shots, got {len(pp_design.get('shots', []))}"

        pp_md = Path(pp_design["prompt_file"])
        pp_kf = Path(pp_design["keyframe_file"])
        pp_zip = Path(pp_task["output_file"])
        assert pp_md.exists() and pp_md.name.endswith("_video_prompts.md")
        md_text = pp_md.read_text(encoding="utf-8")
        assert "```text" in md_text and "镜头 1" in md_text and "镜头 3" in md_text
        assert pp_kf.exists() and pp_kf.stat().st_size > 10000
        assert pp_zip.exists() and pp_zip.suffix.lower() == ".zip"

        with zipfile.ZipFile(pp_zip, "r") as zf:
            names = zf.namelist()
            assert any(n.endswith("_video_prompts.md") for n in names), f"Missing prompts .md in ZIP: {names}"
            assert any(n.endswith(".png") for n in names), f"Missing keyframe .png in ZIP: {names}"

        dl_pp = client.get(f"/tasks/{pp_task_id}/download")
        assert dl_pp.status_code == 200
        assert "zip" in dl_pp.headers.get("content-type", "").lower()
        print(f"[2/3] video_prompt_director PASSED: zip={pp_zip}, md={pp_md}, keyframe={pp_kf}")

        # 3. Test api_generate mode: video_product_ad
        ad_prompt = "一瓶冰镇东方草本气泡水在阳光木桌上缓慢旋转特写，水珠滑落，电影级光影"
        create_ad = client.post(
            "/tasks",
            json={"preset_id": "video_product_ad", "prompt": ad_prompt, "files": []},
        )
        assert create_ad.status_code == 200, create_ad.text
        ad_task_id = create_ad.json()["task_id"]

        ad_task = asyncio.run(_run_orchestrator_task(ad_task_id, ad_prompt))
        assert ad_task["status"] == "done", f"api_generate task failed: {ad_task.get('error')}"
        ad_design = ad_task["design"]
        assert ad_design["video_mode"] == "api_generate"

        mp4_path = Path(ad_task["output_file"])
        assert mp4_path.exists() and mp4_path.suffix.lower() == ".mp4"
        mp4_size = mp4_path.stat().st_size
        assert mp4_size > 50 * 1024, f"Expected MP4 size > 50KB, got {mp4_size} bytes"
        frame_count, vw, vh = _verify_mp4_readable(mp4_path)

        dl_ad = client.get(f"/tasks/{ad_task_id}/download")
        assert dl_ad.status_code == 200
        assert dl_ad.headers.get("content-type", "").lower().startswith("video/mp4")

        vgen = ad_design.get("video_generation", {})
        print(
            f"[3/3] video_product_ad PASSED: mp4={mp4_path} ({mp4_size} bytes, {frame_count} frames @ {vw}x{vh}), "
            f"used_mock={vgen.get('used_mock')}, provider={vgen.get('provider')}"
        )

        print(
            json.dumps(
                {
                    "presets_count": len(presets),
                    "prompt_pack_zip": str(pp_zip),
                    "prompt_pack_md": str(pp_md),
                    "prompt_pack_keyframe": str(pp_kf),
                    "api_generate_mp4": str(mp4_path),
                    "api_generate_bytes": mp4_size,
                    "api_generate_frames": frame_count,
                    "api_generate_resolution": f"{vw}x{vh}",
                    "api_generate_prompts_md": ad_design["prompt_file"],
                    "api_generate_keyframe": ad_design["keyframe_file"],
                    "video_generation": vgen,
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    run_all_tests()
