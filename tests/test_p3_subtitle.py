"""End-to-end live verification for commercial ASS/SRT subtitle alignment & FFmpeg burn-in."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.config import settings
from core.database import get_task, init_db
from core.orchestrator import TaskOrchestrator
from core.server import app
from providers.audio_provider import probe_media_info
from renderers.subtitle_renderer import extract_video_frame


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


def _find_source_video() -> Path:
    preferred = settings.outputs_dir / "lamp_ad_15s_final_bgm.mp4"
    if preferred.exists():
        return preferred
    candidates = sorted(settings.outputs_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    if candidates:
        return candidates[0]
    raise FileNotFoundError("outputs/ 目录下未找到可用于字幕测试的源 .mp4 文件")


def run_all_tests() -> None:
    asyncio.run(init_db())
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)

    from core import server as server_mod

    async def _noop_exec(*args, **kwargs):
        return None

    server_mod.orchestrator.execute_task = _noop_exec  # type: ignore[method-assign]

    with TestClient(app) as client:
        # 1. Verify /presets returns all 20 presets including video_auto_subtitle
        resp = client.get("/presets")
        assert resp.status_code == 200, resp.text
        presets = resp.json()["presets"]
        preset_map = {p["id"]: p for p in presets}
        print(f"[1/4] /presets count = {len(presets)}, ids = {sorted(preset_map)}")
        assert len(presets) == 20, f"Expected 20 presets, got {len(presets)}: {sorted(preset_map)}"
        assert preset_map["video_auto_subtitle"]["engine"] == "video"

        # 2. Verify video_auto_subtitle missing-files triggers need_input
        m_resp = client.post(
            "/tasks",
            json={"preset_id": "video_auto_subtitle", "prompt": "添加极简广告字幕", "files": []},
        )
        assert m_resp.status_code == 200
        m_id = m_resp.json()["task_id"]
        m_task = asyncio.run(_run_orchestrator_task(m_id, "添加极简广告字幕", files=[]))
        assert m_task["status"] == "need_input", f"Expected need_input, got {m_task['status']}"
        print("[2/4] video_auto_subtitle missing-files need_input PASSED")

        # 3. Execute video_voiceover_dub with auto commercial subtitles (minimal_luxury)
        source_mp4 = _find_source_video()
        prompt = "为这条氛围灯广告配一段温暖女声旁白：『一盏微光，照亮归家的温柔时刻。』，采用极简高端广告字幕风格"
        c_resp = client.post(
            "/tasks",
            json={"preset_id": "video_voiceover_dub", "prompt": prompt, "files": [str(source_mp4)]},
        )
        assert c_resp.status_code == 200, c_resp.text
        task_id = c_resp.json()["task_id"]

        done_task = asyncio.run(_run_orchestrator_task(task_id, prompt, files=[str(source_mp4)]))
        assert done_task["status"] == "done", f"video_voiceover_dub failed: {done_task.get('error')}"
        design = done_task["design"]

        assert design["subtitle_style"] == "minimal_luxury"
        ass_path = Path(design["subtitle_ass_file"])
        srt_path = Path(design["subtitle_srt_file"])
        final_mp4 = Path(done_task["output_file"])

        assert ass_path.exists() and ass_path.stat().st_size > 200
        assert srt_path.exists() and srt_path.stat().st_size > 40
        assert final_mp4.exists() and final_mp4.stat().st_size > 100 * 1024

        ass_text = ass_path.read_text(encoding="utf-8-sig")
        assert "PlayResX:" in ass_text and "一盏微光" in ass_text
        srt_text = srt_path.read_text(encoding="utf-8-sig")
        assert "一盏微光" in srt_text

        info = probe_media_info(final_mp4)
        assert info["has_video"] and info["has_audio"] and info["audio_codec"] == "aac"

        dl_mp4 = client.get(f"/tasks/{task_id}/download")
        assert dl_mp4.status_code == 200
        assert dl_mp4.headers.get("content-type", "").lower().startswith("video/mp4")

        print(f"[3/4] video_voiceover_dub + auto subtitles PASSED: mp4={final_mp4}, ass={ass_path}, srt={srt_path}")

        # 4. Extract frame at visible subtitle timestamp (t=1.8s or active cue midpoint)
        cues = design.get("subtitle_cues") or []
        sample_t = 1.8
        if cues:
            mid = (float(cues[0]["start"]) + float(cues[-1]["end"])) / 2.0
            if not (float(cues[0]["start"]) + 0.25 <= sample_t <= float(cues[-1]["end"]) - 0.25):
                sample_t = round(mid, 2)

        frame_png = (settings.outputs_dir / "test_subtitle_frame_check.png").resolve()
        extract_video_frame(final_mp4, time_sec=sample_t, output_png=frame_png)
        assert frame_png.exists() and frame_png.stat().st_size > 50000

        print(f"[4/4] Subtitle frame extracted PASSED: png={frame_png} @ t={sample_t}s")
        print(
            json.dumps(
                {
                    "presets_count": len(presets),
                    "final_mp4": str(final_mp4),
                    "final_mp4_bytes": final_mp4.stat().st_size,
                    "media_info": info,
                    "subtitle_ass": str(ass_path),
                    "subtitle_srt": str(srt_path),
                    "subtitle_style": design["subtitle_style"],
                    "subtitle_cues": cues,
                    "frame_check_png": str(frame_png),
                    "frame_check_time_sec": sample_t,
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    run_all_tests()
