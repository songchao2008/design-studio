"""Thin Typer CLI adapter (dkit) for Design Studio Engine."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

import httpx
import typer
from dotenv import load_dotenv


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
ENV_FILE = PROJECT_ROOT / ".env"
if ENV_FILE.exists():
    load_dotenv(dotenv_path=ENV_FILE, override=False, encoding="utf-8")

app = typer.Typer(
    name="dkit",
    help="Design Studio Engine 命令行调度客户端（一核双壳 CLI 外壳）",
    no_args_is_help=True,
)


LONG_TASK_TIMEOUT = 600.0


def _engine_url() -> str:
    """Resolve Design Studio Engine HTTP endpoint."""
    return os.getenv("DESIGN_ENGINE_URL", "http://127.0.0.1:8765").strip().rstrip("/")


def _print_json(data: Any) -> None:
    """Print UTF-8 formatted JSON to stdout."""
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2))


def _handle_request_error(
    exc: Exception,
    base_url: str,
    task_id: str | None = None,
    source_task_id: str | None = None,
) -> None:
    """Emit a clear Chinese diagnostic message when backend is unreachable, times out, or returns an error."""
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        _print_json(
            {
                "ok": False,
                "error": f"无法连接到 Design Studio Engine 后端服务 ({base_url})。",
                "hint": "请先在项目根目录运行 start.bat，或执行：python -m uvicorn core.server:app --host 127.0.0.1 --port 8765",
            }
        )
        raise typer.Exit(code=1)
    if isinstance(exc, httpx.TimeoutException):
        payload: dict[str, Any] = {
            "ok": False,
            "error": f"客户端等待响应超时（{exc}），服务端可能仍在后台继续处理。",
        }
        if task_id:
            payload["task_id"] = task_id
            payload["hint"] = f"请稍后执行 `python adapters/cli/dkit.py status {task_id}` 查询最终状态。"
        elif source_task_id:
            payload["source_task_id"] = source_task_id
            payload["hint"] = (
                f"裂变任务由源任务 {source_task_id} 触发，服务端仍在后台生成中；"
                f"请访问 {base_url}/gallery 或请求 {base_url}/api/gallery/tasks 获取新生成的 task_id 并使用 `dkit status <task_id>` 查询。"
            )
        else:
            payload["hint"] = f"请访问 {base_url}/gallery 或稍后通过 `dkit status <task_id>` 查询任务结果。"
        _print_json(payload)
        raise typer.Exit(code=1)
    if isinstance(exc, httpx.HTTPStatusError):
        detail: Any
        try:
            detail = exc.response.json()
        except Exception:
            detail = exc.response.text
        _print_json(
            {
                "ok": False,
                "status_code": exc.response.status_code,
                "error": detail,
            }
        )
        raise typer.Exit(code=1)
    err_payload: dict[str, Any] = {"ok": False, "error": str(exc)}
    if task_id:
        err_payload["task_id"] = task_id
    if source_task_id:
        err_payload["source_task_id"] = source_task_id
    _print_json(err_payload)
    raise typer.Exit(code=1)


@app.command("presets")
def cmd_presets(
    category: Optional[str] = typer.Option(
        None,
        "--category",
        "-c",
        help="按场景分类过滤（例如 social、ecommerce、office）",
    ),
) -> None:
    """列出所有可用的设计预设（id、分类、名称、描述与画布规格）。"""
    base_url = _engine_url()
    params = {"category": category} if category else None
    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(f"{base_url}/presets", params=params)
            resp.raise_for_status()
            _print_json(resp.json())
    except Exception as exc:
        _handle_request_error(exc, base_url)


@app.command("brand-kits")
def cmd_brand_kits() -> None:
    """列出已保存的品牌资产库（色板、字体、页脚署名与 Logo 状态）。"""
    base_url = _engine_url()
    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(f"{base_url}/brand-kits")
            resp.raise_for_status()
            _print_json(resp.json())
    except Exception as exc:
        _handle_request_error(exc, base_url)


@app.command("consult")
def cmd_consult(
    message: str = typer.Option(..., "--message", "--prompt", "-m", help="用户的原始设计需求或对选择题的回复（如 '1A 2B'）"),
    session_id: str = typer.Option("", "--session", "-s", help="多轮引导会话 ID（首轮留空，第 2 轮传入上一轮返回的 session_id）"),
    files: list[str] = typer.Option(
        [],
        "--files",
        "--file",
        "-f",
        help="可选本地素材或参考文件路径",
    ),
    brand_kit: str = typer.Option("", "--brand-kit", "-b", help="可选品牌资产库 ID（如 demo_coffee），锁定品牌色板/字体/署名"),
) -> None:
    """智能设计顾问：诊断模糊需求、提供 A/B/C 引导选项并翻译为专业级设计 Brief。"""
    base_url = _engine_url()
    resolved_files = [
        str(Path(f).resolve()) if Path(f).exists() else f
        for f in files
    ]
    payload = {
        "message": message,
        "session_id": session_id,
        "files": resolved_files,
        "brand_kit_id": brand_kit,
    }
    try:
        with httpx.Client(timeout=60.0) as client:
            resp = client.post(f"{base_url}/consult", json=payload)
            resp.raise_for_status()
            _print_json(resp.json())
    except Exception as exc:
        _handle_request_error(exc, base_url)


@app.command("create")
def cmd_create(
    preset_id: str = typer.Option(..., "--preset", "-p", help="预设 ID，例如 social_xhs_cover / freeform_design / style_clone"),
    prompt: str = typer.Option(..., "--prompt", "-m", help="设计需求描述"),
    files: list[str] = typer.Option(
        [],
        "--files",
        "--file",
        "-f",
        help="可选本地素材或参考图路径（可多次传入 -f / --files）",
    ),
    brand_kit: str = typer.Option("", "--brand-kit", "-b", help="可选品牌资产库 ID（如 demo_coffee），锁定品牌色板/字体/署名"),
) -> None:
    """提交设计任务，毫秒级返回 task_id。"""
    base_url = _engine_url()
    resolved_files = [
        str(Path(f).resolve()) if Path(f).exists() else f
        for f in files
    ]
    payload = {
        "preset_id": preset_id,
        "prompt": prompt,
        "files": resolved_files,
        "brand_kit_id": brand_kit,
    }
    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(f"{base_url}/tasks", json=payload)
            resp.raise_for_status()
            _print_json(resp.json())
    except Exception as exc:
        _handle_request_error(exc, base_url)


@app.command("status")
def cmd_status(
    task_id: str = typer.Argument(..., help="任务 ID"),
) -> None:
    """查询任务当前状态、追问内容、VLM 质检报告与最新成品路径。"""
    base_url = _engine_url()
    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(f"{base_url}/tasks/{task_id}")
            resp.raise_for_status()
            _print_json(resp.json())
    except Exception as exc:
        _handle_request_error(exc, base_url, task_id=task_id)


@app.command("reply")
def cmd_reply(
    task_id: str = typer.Argument(..., help="任务 ID"),
    answer: str = typer.Option(..., "--answer", "-a", help="补充追问回答或局部修改指令"),
    files: list[str] = typer.Option(
        [],
        "--files",
        "--file",
        "-f",
        help="可选新增或替换的本地素材/参考图路径",
    ),
) -> None:
    """在 need_input 状态回答追问，或在 done 状态提交局部微调指令。"""
    base_url = _engine_url()
    resolved_files = [
        str(Path(f).resolve()) if Path(f).exists() else f
        for f in files
    ]
    payload = {
        "answer": answer,
        "files": resolved_files,
    }
    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(f"{base_url}/tasks/{task_id}/reply", json=payload)
            resp.raise_for_status()
            _print_json(resp.json())
    except Exception as exc:
        _handle_request_error(exc, base_url, task_id=task_id)


@app.command("repurpose")
def cmd_repurpose(
    task_id: str = typer.Argument(..., help="已完成（done）的原任务 ID"),
    formats: list[str] = typer.Option(
        ...,
        "--format",
        "--formats",
        "-f",
        help="目标尺寸规格（可多次传入 -f，或逗号分隔）：xhs_3_4 / wechat_16_9 / moments_1_1 / douyin_9_16 / WxH",
    ),
) -> None:
    """一稿多端尺寸裂变：锁定原任务视觉 DNA 与文案，按多个画幅重构版式并打包 .zip。"""
    base_url = _engine_url()
    expanded: list[str] = []
    for item in formats:
        for part in str(item).split(","):
            cleaned = part.strip()
            if cleaned:
                expanded.append(cleaned)
    try:
        with httpx.Client(timeout=LONG_TASK_TIMEOUT) as client:
            resp = client.post(
                f"{base_url}/tasks/{task_id}/repurpose",
                json={"target_formats": expanded},
            )
            resp.raise_for_status()
            _print_json(resp.json())
    except Exception as exc:
        _handle_request_error(exc, base_url, source_task_id=task_id)


@app.command("download")
def cmd_download(
    task_id: str = typer.Argument(..., help="任务 ID"),
    output: Path = typer.Option(..., "--output", "-o", help="下载保存路径（支持 .png/.zip/.pptx/.pdf/.mp4/.md 文件或目标目录）"),
) -> None:
    """将已完成任务的最新成品（PNG/ZIP/PPTX/PDF/MP4/MD）拉取到本地指定路径。"""
    base_url = _engine_url()
    target = output.resolve()
    try:
        with httpx.Client(timeout=LONG_TASK_TIMEOUT) as client:
            resp = client.get(f"{base_url}/tasks/{task_id}/download")
            resp.raise_for_status()
            if target.exists() and target.is_dir():
                cd = resp.headers.get("content-disposition", "")
                filename = f"{task_id}.bin"
                if "filename=" in cd:
                    filename = cd.split("filename=", 1)[1].strip().strip('"').strip("'")
                target = (target / filename).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(resp.content)
            _print_json(
                {
                    "ok": True,
                    "task_id": task_id,
                    "saved_to": str(target),
                    "content_type": resp.headers.get("content-type", ""),
                    "bytes": len(resp.content),
                }
            )
    except Exception as exc:
        _handle_request_error(exc, base_url, task_id=task_id)


if __name__ == "__main__":
    app()
