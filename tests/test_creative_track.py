"""Live MiniMax-M4 end-to-end verification for freeform_design & style_clone."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEST_PORT = "8766"
TEST_BASE_URL = f"http://127.0.0.1:{TEST_PORT}"


def _start_ephemeral_server() -> tuple[subprocess.Popen[str], Path]:
    """Start uvicorn on an isolated test port (8766) with stdout/stderr logged to a temp file."""
    env = os.environ.copy()
    env["DESIGN_ENGINE_URL"] = TEST_BASE_URL
    env["PYTHONUTF8"] = "1"
    log_path = Path(tempfile.gettempdir()) / "dkit_creative_test_server.log"
    log_handle = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "core.server:app",
            "--host",
            "127.0.0.1",
            "--port",
            TEST_PORT,
        ],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 25.0
    while time.time() < deadline:
        if proc.poll() is not None:
            log_handle.close()
            out = log_path.read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"uvicorn exited early ({proc.returncode}):\n{out}")
        try:
            r = httpx.get(f"{TEST_BASE_URL}/health", timeout=2.0)
            if r.status_code == 200:
                log_handle.close()
                return proc, log_path
        except Exception:
            pass
        time.sleep(0.4)
    proc.terminate()
    log_handle.close()
    raise TimeoutError("等待测试服务端启动超时")


def _run_dkit(*args: str) -> dict[str, Any]:
    """Run adapters/cli/dkit.py pointing at TEST_BASE_URL and parse UTF-8 JSON."""
    env = os.environ.copy()
    env["DESIGN_ENGINE_URL"] = TEST_BASE_URL
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "adapters" / "cli" / "dkit.py"), *args],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"dkit {' '.join(args)} failed ({proc.returncode}):\n{proc.stdout}\n{proc.stderr}")
    return json.loads(proc.stdout)


def _poll_until(task_id: str, targets: set[str], timeout_s: float = 300.0) -> dict[str, Any]:
    """Poll status via HTTP until reaching a target state, then confirm via CLI status."""
    deadline = time.time() + timeout_s
    with httpx.Client(timeout=30.0) as client:
        while time.time() < deadline:
            resp = client.get(f"{TEST_BASE_URL}/tasks/{task_id}")
            resp.raise_for_status()
            st = resp.json()
            if st["status"] == "failed":
                raise AssertionError(f"Task {task_id} failed: {st.get('error')}")
            if st["status"] in targets:
                return _run_dkit("status", task_id)
            time.sleep(2.5)
    raise TimeoutError(f"Task {task_id} timed out")


def _verify_png(path_str: str | None) -> tuple[Path, int, tuple[int, int]]:
    assert path_str, "output_file is empty"
    p = Path(path_str)
    assert p.exists() and p.is_file(), f"PNG missing: {p}"
    size = p.stat().st_size
    assert size > 20 * 1024, f"PNG too small ({size}B): {p}"
    with Image.open(p) as im:
        im.verify()
    with Image.open(p) as im2:
        dims = im2.size
    return p, size, dims


def main() -> None:
    proc, log_path = _start_ephemeral_server()
    try:
        # 1. Verify GET /presets returns all 8 presets including freeform_design and style_clone
        print("[1/4] 验证 GET /presets 返回全量 8 个预设...")
        presets_data = _run_dkit("presets")
        preset_ids = {p["id"] for p in presets_data["presets"]}
        assert {"freeform_design", "style_clone"}.issubset(preset_ids), f"Missing creative presets: {preset_ids}"
        assert presets_data["count"] == 8, f"Expected 8 presets, got {presets_data['count']}: {sorted(preset_ids)}"
        print(f"      -> 预设数量: {presets_data['count']}, IDs: {sorted(preset_ids)}")

        # 2. Verify style_clone without --files triggers need_input
        print("[2/4] 验证 style_clone 未传参考图时自动挂起 need_input...")
        no_file_res = _run_dkit("create", "-p", "style_clone", "-m", "2026 跨境电商 AI 选品实战课")
        no_file_st = _poll_until(no_file_res["task_id"], {"need_input"}, timeout_s=30.0)
        assert no_file_st["clarify_question"], "Expected clarify_question when reference image is missing"
        print(f"      -> 追问提示: {no_file_st['clarify_question']}")

        # 3. Live MiniMax-M4 freeform_design test
        print("[3/4] 实测 freeform_design（宋代极简山水美学 × 现代独立咖啡馆开业海报）...")
        free_res = _run_dkit(
            "create",
            "-p",
            "freeform_design",
            "-m",
            "做一张【宋代极简山水美学 × 现代独立咖啡馆开业】海报，米宣纸质感，竖排书法感副标题，克制高级",
        )
        free_task_id = free_res["task_id"]
        free_done = _poll_until(free_task_id, {"done"}, timeout_s=300.0)
        f_path, f_size, f_dims = _verify_png(free_done["output_file"])
        assert free_done["design_json"] and "<html" in free_done["design_json"].get("html", "").lower()
        print(f"      -> 自由创意成品: {f_path}")
        print(f"      -> 尺寸与大小: {f_dims}, {f_size} bytes")
        print(f"      -> VLM 质检反馈:\n{free_done.get('critic_report')}")

        # 4. Live MiniMax-M4 style_clone test via CLI --files
        ref_img = PROJECT_ROOT / "outputs" / "preview_xhs_cyber_03.png"
        assert ref_img.exists(), f"Reference image missing: {ref_img}"
        print(f"[4/4] 实测 style_clone（参考图: {ref_img.name} -> 新文案: 2026 跨境电商 AI 选品实战课）...")
        clone_res = _run_dkit(
            "create",
            "-p",
            "style_clone",
            "-m",
            "2026 跨境电商 AI 选品实战课",
            "--files",
            str(ref_img),
        )
        clone_task_id = clone_res["task_id"]
        clone_done = _poll_until(clone_task_id, {"done"}, timeout_s=300.0)
        c_path, c_size, c_dims = _verify_png(clone_done["output_file"])
        assert clone_done["design_json"] and clone_done["design_json"].get("style_dna")
        assert "<html" in clone_done["design_json"].get("html", "").lower()
        print(f"      -> 风格复刻成品: {c_path}")
        print(f"      -> 尺寸与大小: {c_dims}, {c_size} bytes")
        print(f"      -> style_dna 摘要: {clone_done['design_json']['style_dna'][:220]}...")
        print(f"      -> VLM 质检反馈:\n{clone_done.get('critic_report')}")

        print("\nCREATIVE_TRACK_E2E_PASSED")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
