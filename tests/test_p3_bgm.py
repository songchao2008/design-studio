"""End-to-end automated acceptance tests for P3 BGM Generation & Dual-Track Video Mixing."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.config import settings
from core.database import get_task, init_db
from core.orchestrator import TaskOrchestrator
from core.server import app
from providers.audio_provider import mix_bgm_with_video, probe_media_info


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


def _find_existing_mp4() -> Path:
    candidates = sorted(
        [p for p in settings.outputs_dir.glob("*.mp4") if "_bgm_" not in p.name],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if candidates:
        return candidates[0]
    raise FileNotFoundError("outputs/ 目录下未找到可用于配乐测试的源 .mp4 文件")


def _make_video_with_sfx_audio(src_mp4: Path, out_mp4: Path) -> Path:
    """Create a temporary MP4 copy that carries a subtle original SFX audio track for dual-track mix verification."""
    with tempfile.TemporaryDirectory(prefix="dse_sfx_") as tmp_dir:
        tmp_in = Path(tmp_dir) / "in.mp4"
        tmp_out = Path(tmp_dir) / "with_sfx.mp4"
        shutil.copy2(src_mp4, tmp_in)
        proc = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(tmp_in),
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=520:duration=4",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-shortest",
                str(tmp_out),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        assert proc.returncode == 0 and tmp_out.exists(), f"Failed creating SFX video: {proc.stderr}"
        out_mp4.write_bytes(tmp_out.read_bytes())
    return out_mp4


def run_all_tests() -> None:
    asyncio.run(init_db())
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)

    from core import server as server_mod

    async def _noop_exec(*args, **kwargs):
        return None

    server_mod.orchestrator.execute_task = _noop_exec  # type: ignore[method-assign]

    with TestClient(app) as client:
        # 1. Verify /presets returns all 18 presets including video_bgm_mix
        resp = client.get("/presets")
        assert resp.status_code == 200, f"GET /presets failed: {resp.text}"
        presets = resp.json()["presets"]
        preset_map = {p["id"]: p for p in presets}
        print(f"[1/4] /presets count = {len(presets)}, ids = {sorted(preset_map)}")
        assert len(presets) == 18, f"Expected 18 presets, got {len(presets)}: {sorted(preset_map)}"
        assert preset_map["video_bgm_mix"]["engine"] == "video"

        # 2. Verify video_bgm_mix triggers need_input when no video file is provided
        missing_resp = client.post(
            "/tasks",
            json={"preset_id": "video_bgm_mix", "prompt": "配一段温暖极简钢琴BGM", "files": []},
        )
        assert missing_resp.status_code == 200
        missing_id = missing_resp.json()["task_id"]
        missing_task = asyncio.run(_run_orchestrator_task(missing_id, "配一段温暖极简钢琴BGM", files=[]))
        assert missing_task["status"] == "need_input", f"Expected need_input, got {missing_task['status']}"
        print(f"[2/4] video_bgm_mix missing-files need_input PASSED: {missing_task['clarify_question']}")

        # 3. Test video_bgm_mix end-to-end with existing outputs/*.mp4 (plus verify dual-track amix branch)
        source_mp4 = _find_existing_mp4()
        mix_prompt = "为这条氛围灯广告配一段温暖极简的钢琴氛围 BGM，保留原片触控音效"
        create_mix = client.post(
            "/tasks",
            json={"preset_id": "video_bgm_mix", "prompt": mix_prompt, "files": [str(source_mp4)]},
        )
        assert create_mix.status_code == 200, create_mix.text
        mix_task_id = create_mix.json()["task_id"]

        mix_task = asyncio.run(_run_orchestrator_task(mix_task_id, mix_prompt, files=[str(source_mp4)]))
        assert mix_task["status"] == "done", f"video_bgm_mix task failed: {mix_task.get('error')}"
        mix_design = mix_task["design"]
        assert mix_design["video_mode"] == "bgm_mix"
        assert mix_design["keep_original_sfx"] is True

        mixed_mp4 = Path(mix_task["output_file"])
        bgm_file = Path(mix_design["bgm_file"])
        assert mixed_mp4.exists() and mixed_mp4.suffix.lower() == ".mp4"
        assert mixed_mp4.stat().st_size > 100 * 1024
        assert bgm_file.exists() and bgm_file.stat().st_size > 10 * 1024

        info = probe_media_info(mixed_mp4)
        assert info["has_video"] and info["has_audio"], f"Invalid streams in mixed MP4: {info}"
        assert info["audio_codec"] == "aac", f"Expected aac audio codec, got {info['audio_codec']}"

        # Also test dual-track amix path explicitly on a video that contains original SFX audio
        sfx_src = (settings.outputs_dir / "test_p3_bgm_sfx_src.mp4").resolve()
        sfx_out = (settings.outputs_dir / "test_p3_bgm_dual_amix.mp4").resolve()
        _make_video_with_sfx_audio(source_mp4, sfx_src)
        mix_bgm_with_video(sfx_src, bgm_file, sfx_out, keep_original_sfx=True)
        dual_info = probe_media_info(sfx_out)
        assert dual_info["has_video"] and dual_info["has_audio"] and dual_info["audio_codec"] == "aac"

        dl_mix = client.get(f"/tasks/{mix_task_id}/download")
        assert dl_mix.status_code == 200
        assert dl_mix.headers.get("content-type", "").lower().startswith("video/mp4")

        bgm_gen = mix_design.get("bgm_generation", {})
        print(
            f"[3/4] video_bgm_mix PASSED: mp4={mixed_mp4} ({mixed_mp4.stat().st_size} bytes, info={info}), "
            f"used_mock={bgm_gen.get('used_mock')}, provider={bgm_gen.get('provider')}"
        )

        # 4. Verify video_prompt_director now outputs independent BGM English code block in _video_prompts.md
        pp_prompt = "为一款极简东方氛围灯策划 15 秒商业短片，3 个镜头，配舒缓原声钢琴配乐"
        create_pp = client.post(
            "/tasks",
            json={"preset_id": "video_prompt_director", "prompt": pp_prompt, "files": []},
        )
        assert create_pp.status_code == 200
        pp_task_id = create_pp.json()["task_id"]
        pp_task = asyncio.run(_run_orchestrator_task(pp_task_id, pp_prompt))
        assert pp_task["status"] == "done", f"prompt_director failed: {pp_task.get('error')}"

        pp_md = Path(pp_task["design"]["prompt_file"])
        assert pp_md.exists()
        md_text = pp_md.read_text(encoding="utf-8")
        assert "BGM 商业配乐提示词" in md_text
        assert "Instrumental only, no vocals" in md_text
        assert md_text.count("```text") >= 7, "Expected 3x2 shot code blocks + 1 BGM English code block"
        print(f"[4/4] video_prompt_director BGM prompt section PASSED: md={pp_md}")

        print(
            json.dumps(
                {
                    "presets_count": len(presets),
                    "source_video": str(source_mp4),
                    "mixed_mp4": str(mixed_mp4),
                    "mixed_mp4_bytes": mixed_mp4.stat().st_size,
                    "mixed_media_info": info,
                    "dual_track_amix_mp4": str(sfx_out),
                    "bgm_file": str(bgm_file),
                    "bgm_generation": bgm_gen,
                    "prompt_director_md": str(pp_md),
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    run_all_tests()
