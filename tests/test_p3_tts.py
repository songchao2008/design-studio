"""End-to-end live verification for Qwen qwen-audio-3.0-tts-plus voiceover + 3-track mixing."""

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
    raise FileNotFoundError("outputs/ 目录下缺少可用于旁白混音的测试视频")


def run_all_tests() -> None:
    asyncio.run(init_db())
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)

    from core import server as server_mod

    async def _noop_exec(*args, **kwargs):
        return None

    server_mod.orchestrator.execute_task = _noop_exec  # type: ignore[method-assign]

    with TestClient(app) as client:
        # 1. Verify /presets returns all 19 presets including video_voiceover_dub
        resp = client.get("/presets")
        assert resp.status_code == 200, resp.text
        presets = resp.json()["presets"]
        preset_map = {p["id"]: p for p in presets}
        print(f"[1/3] /presets count = {len(presets)}, ids = {sorted(preset_map)}")
        assert len(presets) == 19, f"Expected 19 presets, got {len(presets)}: {sorted(preset_map)}"
        assert preset_map["video_voiceover_dub"]["engine"] == "video"

        # 2. Missing files -> need_input
        m_resp = client.post(
            "/tasks",
            json={"preset_id": "video_voiceover_dub", "prompt": "配一段女声旁白", "files": []},
        )
        assert m_resp.status_code == 200
        m_id = m_resp.json()["task_id"]
        m_task = asyncio.run(_run_orchestrator_task(m_id, "配一段女声旁白", files=[]))
        assert m_task["status"] == "need_input", f"Expected need_input, got {m_task['status']}"
        print(f"[2/3] video_voiceover_dub missing-files need_input PASSED")

        # 3. Live Qwen qwen-audio-3.0-tts-plus + 3-track mixing test
        source_mp4 = _find_source_video()
        src_info = probe_media_info(source_mp4)
        dub_prompt = "为这条氛围灯广告配一段温暖治愈的女声旁白：『一盏微光，照亮归家的温柔时刻。』，保留原片音效并叠入轻柔钢琴 BGM"
        c_resp = client.post(
            "/tasks",
            json={"preset_id": "video_voiceover_dub", "prompt": dub_prompt, "files": [str(source_mp4)]},
        )
        assert c_resp.status_code == 200, c_resp.text
        task_id = c_resp.json()["task_id"]

        done_task = asyncio.run(_run_orchestrator_task(task_id, dub_prompt, files=[str(source_mp4)]))
        assert done_task["status"] == "done", f"video_voiceover_dub failed: {done_task.get('error')}"

        design = done_task["design"]
        assert design["video_mode"] == "voiceover_mix"
        tts_gen = design["tts_generation"]
        assert tts_gen["used_mock"] is False, f"Expected real Qwen TTS, got fallback: {tts_gen}"
        assert tts_gen["provider"] == "qwen"
        assert tts_gen["model"] == "qwen-audio-3.0-tts-plus"
        assert tts_gen["voice"] == "longanlingxin"

        vo_mp3 = Path(design["voiceover_file"])
        assert vo_mp3.exists() and vo_mp3.suffix.lower() == ".mp3"
        vo_info = probe_media_info(vo_mp3)
        assert vo_info["has_audio"] and vo_info["duration"] > 1.0, f"Invalid voiceover MP3: {vo_info}"

        final_mp4 = Path(done_task["output_file"])
        assert final_mp4.exists() and final_mp4.suffix.lower() == ".mp4"
        out_info = probe_media_info(final_mp4)
        assert out_info["has_video"] and out_info["has_audio"]
        assert out_info["audio_codec"] == "aac"
        assert abs(out_info["duration"] - src_info["duration"]) < 0.8, (
            f"Duration mismatch: src={src_info['duration']} vs out={out_info['duration']}"
        )

        dl_resp = client.get(f"/tasks/{task_id}/download")
        assert dl_resp.status_code == 200
        assert dl_resp.headers.get("content-type", "").lower().startswith("video/mp4")

        print(
            f"[3/3] video_voiceover_dub LIVE QWEN TTS + 3-TRACK MIX PASSED: "
            f"mp4={final_mp4} ({final_mp4.stat().st_size} bytes, {out_info['duration']:.2f}s)"
        )
        print(
            json.dumps(
                {
                    "presets_count": len(presets),
                    "voiceover_mp3": str(vo_mp3),
                    "voiceover_info": vo_info,
                    "tts_generation": tts_gen,
                    "final_mp4": str(final_mp4),
                    "final_mp4_bytes": final_mp4.stat().st_size,
                    "final_media_info": out_info,
                    "bgm_file": design.get("bgm_file", ""),
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    run_all_tests()
