"""End-to-end acceptance test suite for Design Studio Engine."""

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
from PIL import Image, ImageDraw


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BASE_URL = os.getenv("DESIGN_ENGINE_URL", "http://127.0.0.1:8765").strip().rstrip("/")


def _is_server_healthy() -> bool:
    """Check whether Design Studio Engine is already responding on BASE_URL."""
    try:
        resp = httpx.get(f"{BASE_URL}/health", timeout=2.0)
        return resp.status_code == 200
    except Exception:
        return False


def _start_server() -> subprocess.Popen[str]:
    """Launch uvicorn FastAPI server in a child process."""
    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "core.server:app",
        "--host",
        "127.0.0.1",
        "--port",
        "8765",
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    deadline = time.time() + 25.0
    while time.time() < deadline:
        if proc.poll() is not None:
            output = proc.stdout.read() if proc.stdout else ""
            raise RuntimeError(f"uvicorn 提前退出 (code={proc.returncode}):\n{output}")
        if _is_server_healthy():
            return proc
        time.sleep(0.4)
    proc.terminate()
    raise TimeoutError("等待 uvicorn 启动超时（25s）")


def _poll_until(
    client: httpx.Client,
    task_id: str,
    target_statuses: set[str],
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    """Poll GET /tasks/{task_id} until status enters target_statuses."""
    deadline = time.time() + timeout_s
    last_payload: dict[str, Any] = {}
    while time.time() < deadline:
        resp = client.get(f"{BASE_URL}/tasks/{task_id}")
        resp.raise_for_status()
        last_payload = resp.json()
        status = last_payload.get("status")
        if status == "failed":
            raise AssertionError(f"任务 {task_id} 失败: {last_payload.get('error')}")
        if status in target_statuses:
            return last_payload
        time.sleep(0.5)
    raise TimeoutError(f"任务 {task_id} 轮询超时，最后状态: {last_payload}")


def _assert_valid_png(path_str: str | None, min_bytes: int = 20 * 1024) -> tuple[int, tuple[int, int]]:
    """Verify PNG exists, exceeds min_bytes, and opens cleanly via Pillow."""
    assert path_str, "output_file 为空"
    png_path = Path(path_str)
    assert png_path.exists() and png_path.is_file(), f"PNG 文件不存在: {png_path}"
    size = png_path.stat().st_size
    assert size > min_bytes, f"PNG 文件过小 ({size} bytes <= {min_bytes} bytes): {png_path}"
    with Image.open(png_path) as img:
        img.verify()
    with Image.open(png_path) as img2:
        dims = img2.size
    return size, dims


def _create_sample_product_png(path: Path) -> Path:
    """Create a synthetic transparent-background product image for e-commerce hero test."""
    img = Image.new("RGBA", (600, 600), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([140, 80, 460, 520], radius=48, fill=(28, 25, 23, 255))
    draw.rounded_rectangle([175, 130, 425, 290], radius=24, fill=(217, 119, 6, 255))
    draw.ellipse([235, 340, 365, 470], fill=(245, 245, 244, 255))
    img.save(path, format="PNG")
    return path


def run_e2e() -> None:
    """Execute full end-to-end acceptance checks."""
    server_proc: subprocess.Popen[str] | None = None
    temp_product_path = Path(tempfile.gettempdir()) / "dkit_test_product.png"
    temp_download_path = Path(tempfile.gettempdir()) / "dkit_test_download_v2.png"

    if not _is_server_healthy():
        print("[0/6] 启动本地 Design Studio Engine 后端服务...")
        server_proc = _start_server()
    else:
        print("[0/6] 检测到端口 8765 已有服务运行，直接接入验证。")

    try:
        with httpx.Client(timeout=30.0) as client:
            # 1. List presets
            print("[1/6] 验证 GET /presets ...")
            presets_resp = client.get(f"{BASE_URL}/presets")
            presets_resp.raise_for_status()
            presets = presets_resp.json()["presets"]
            preset_ids = {p["id"] for p in presets}
            assert {"social_xhs_cover", "ecom_product_hero", "office_ppt_beautify"}.issubset(preset_ids)
            print(f"      -> 预设数量: {len(presets)}, IDs: {sorted(preset_ids)}")

            # 2. Test need_input clarification -> reply -> done
            print("[2/6] 验证 need_input 追问与补充回答闭环 ...")
            short_create = client.post(
                f"{BASE_URL}/tasks",
                json={"preset_id": "social_xhs_cover", "prompt": "封面"},
            )
            short_create.raise_for_status()
            clarify_task_id = short_create.json()["task_id"]
            clarify_state = _poll_until(client, clarify_task_id, {"need_input"})
            assert clarify_state.get("clarify_question"), "未生成 clarify_question"
            clarify_reply = client.post(
                f"{BASE_URL}/tasks/{clarify_task_id}/reply",
                json={"answer": "帮我做一个职场 AI 效率神器合集的小红书封面，清爽高级风格"},
            )
            clarify_reply.raise_for_status()
            clarify_done = _poll_until(client, clarify_task_id, {"done"})
            c_size, c_dims = _assert_valid_png(clarify_done["output_file"])
            print(f"      -> 追问闭环完成: version={clarify_done['version']}, size={c_size}B, dims={c_dims}")

            # 3. Primary Xiaohongshu cover v1 -> reply revision -> v2 -> download
            print("[3/6] 验证小红书封面 v1 生成 -> reply 修改主标题与配色 -> v2 验收 ...")
            create_resp = client.post(
                f"{BASE_URL}/tasks",
                json={
                    "preset_id": "social_xhs_cover",
                    "prompt": "写一个面向自由职业者的 AI 自动化工作流攻略封面，暖色系高点击风格",
                },
            )
            create_resp.raise_for_status()
            xhs_task_id = create_resp.json()["task_id"]

            v1_state = _poll_until(client, xhs_task_id, {"done"})
            assert v1_state["version"] == 1
            v1_path = v1_state["output_file"]
            v1_size, v1_dims = _assert_valid_png(v1_path)
            assert v1_dims == (1800, 2400), f"预期 2x 900x1200=(1800, 2400)，实际 {v1_dims}"

            reply_resp = client.post(
                f"{BASE_URL}/tasks/{xhs_task_id}/reply",
                json={"answer": "把主标题改为“2026 效率翻倍神器”，配色换成黑金高级感"},
            )
            reply_resp.raise_for_status()

            v2_state = _poll_until(client, xhs_task_id, {"done"})
            assert v2_state["version"] == 2
            v2_path = v2_state["output_file"]
            assert v2_path != v1_path
            assert "2026 效率翻倍神器" in v2_state["design_json"]["title"]
            assert v2_state["design_json"]["theme"]["is_dark"] is True

            # Verify BOTH v1 and v2 PNG files exist and exceed 20KB
            v1_size_again, _ = _assert_valid_png(v1_path)
            v2_size, v2_dims = _assert_valid_png(v2_path)
            assert v1_size_again == v1_size

            # Verify download endpoint
            dl_resp = client.get(f"{BASE_URL}/tasks/{xhs_task_id}/download")
            dl_resp.raise_for_status()
            temp_download_path.write_bytes(dl_resp.content)
            assert dl_resp.content == Path(v2_path).read_bytes()
            print(
                f"      -> v1: {Path(v1_path).name} ({v1_size}B, {v1_dims}) | "
                f"v2: {Path(v2_path).name} ({v2_size}B, {v2_dims}) | 下载字节一致"
            )

            # 4. E-commerce product hero with local product image
            print("[4/6] 验证电商主图 (含本地商品图合成) ...")
            _create_sample_product_png(temp_product_path)
            ecom_resp = client.post(
                f"{BASE_URL}/tasks",
                json={
                    "preset_id": "ecom_product_hero",
                    "prompt": "智能便携手冲咖啡机，主打30秒萃取与礼盒装",
                    "files": [str(temp_product_path)],
                },
            )
            ecom_resp.raise_for_status()
            ecom_done = _poll_until(client, ecom_resp.json()["task_id"], {"done"})
            ecom_size, ecom_dims = _assert_valid_png(ecom_done["output_file"])
            assert ecom_dims == (2400, 3200), f"预期 (2400, 3200)，实际 {ecom_dims}"
            print(f"      -> 电商主图通过: {Path(ecom_done['output_file']).name} ({ecom_size}B, {ecom_dims})")

            # 5. Office PPT slide
            print("[5/6] 验证商业汇报 PPT 观点页 ...")
            ppt_resp = client.post(
                f"{BASE_URL}/tasks",
                json={
                    "preset_id": "office_ppt_beautify",
                    "prompt": "2026 年度 AI 视觉中台降本增效战略复盘，重点展示人效与零错字率",
                },
            )
            ppt_resp.raise_for_status()
            ppt_done = _poll_until(client, ppt_resp.json()["task_id"], {"done"})
            ppt_size, ppt_dims = _assert_valid_png(ppt_done["output_file"])
            assert ppt_dims == (3840, 2160), f"预期 (3840, 2160)，实际 {ppt_dims}"
            print(f"      -> PPT 页面通过: {Path(ppt_done['output_file']).name} ({ppt_size}B, {ppt_dims})")

        # 6. CLI dkit.py presets smoke test
        print("[6/6] 验证 CLI dkit.py presets 命令 ...")
        cli_proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "adapters" / "cli" / "dkit.py"), "presets"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        cli_json = json.loads(cli_proc.stdout)
        assert cli_json["count"] >= 3
        print("      -> CLI 输出合法 UTF-8 JSON，验收全部通过！")
        print("\nALL_E2E_TESTS_PASSED")
    finally:
        temp_product_path.unlink(missing_ok=True)
        temp_download_path.unlink(missing_ok=True)
        if server_proc is not None:
            server_proc.terminate()
            try:
                server_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server_proc.kill()


if __name__ == "__main__":
    run_e2e()
