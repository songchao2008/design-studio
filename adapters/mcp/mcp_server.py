"""FastMCP / MCPServer adapter exposing 8 tools for Design Studio Engine."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:
    from mcp.server.fastmcp import FastMCP


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
ENV_FILE = PROJECT_ROOT / ".env"
if ENV_FILE.exists():
    load_dotenv(dotenv_path=ENV_FILE, override=False, encoding="utf-8")

mcp = FastMCP("design-studio")


def _engine_url() -> str:
    """Return configured Design Studio Engine base URL."""
    return os.getenv("DESIGN_ENGINE_URL", "http://127.0.0.1:8765").strip().rstrip("/")


def _connection_error_payload(base_url: str) -> dict[str, Any]:
    """Return structured Chinese error guidance when backend is not running."""
    return {
        "ok": False,
        "error": f"无法连接到 Design Studio Engine 后端服务 ({base_url})。",
        "hint": "请先启动后端服务：在项目根目录运行 start.bat，或执行 python -m uvicorn core.server:app --host 127.0.0.1 --port 8765",
    }


def _http_error_payload(exc: httpx.HTTPStatusError) -> dict[str, Any]:
    """Extract structured HTTP error details."""
    try:
        detail = exc.response.json()
    except Exception:
        detail = exc.response.text
    return {
        "ok": False,
        "status_code": exc.response.status_code,
        "error": detail,
    }


@mcp.tool()
async def list_design_presets(category: str | None = None) -> dict[str, Any]:
    """列出 Design Studio Engine 所有可用的视觉设计预设（预设 ID、分类、名称、描述、画布尺寸与输入要求）。

    当你需要开始任何视觉设计任务时，必须先调用本工具确认准确的 preset_id。
    参数：
      - category: 可选分类过滤（例如 "social"、"ecommerce"、"office"），不传则返回全部预设。
    """
    base_url = _engine_url()
    params = {"category": category} if category else None
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(f"{base_url}/presets", params=params)
            resp.raise_for_status()
            return resp.json()
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return _connection_error_payload(base_url)
    except httpx.HTTPStatusError as exc:
        return _http_error_payload(exc)


@mcp.tool()
async def list_brand_kits() -> dict[str, Any]:
    """列出已保存的品牌资产库（Brand Kit）：品牌 ID、名称、行业、色板、字体与页脚署名。

    当用户要求“沿用上次的品牌规范 / 老客户品牌色 / 同一账号视觉统一”时，
    先调用本工具获取准确的 brand_kit_id，再传给 create_design_task 或 consult_design_brief。
    """
    base_url = _engine_url()
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(f"{base_url}/brand-kits")
            resp.raise_for_status()
            return resp.json()
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return _connection_error_payload(base_url)
    except httpx.HTTPStatusError as exc:
        return _http_error_payload(exc)


@mcp.tool()
async def consult_design_brief(
    user_message: str,
    session_id: str = "",
    files: list[str] | None = None,
    brand_kit_id: str = "",
) -> dict[str, Any]:
    """智能设计顾问：分场景槽位收敛 + 默认方案 + 针对性追问 + 结构化执行 Brief。

    【强制调用规则 — 违反视为流程错误】
    在以下任一情况成立时，**必须先调用本工具**收敛需求，**不得直接调用 `create_design_task`**：
    1. 用户需求简短/模糊（通常不超过 2 句），例如“帮我做张图”“做套闲鱼商品图”“用 design-studio 做一张图片，主题是 XXX”；
    2. 用户未给出核心文案（主标题 / 副标题 / 卖点要点）；
    3. 用户未给出视觉风格或配色方向；
    4. 用户未给出画幅或交付形态（单张封面 / 多页套图 / 详情页 / PPT / 视频等）；
    5. 用户明确说“都行”“你帮我定”“按默认来”——此时也应先走本工具，让顾问输出建议默认方案再执行。

    【可跳过本工具直接调用 `create_design_task` 的唯一情形】
    - 用户已给出完整 Brief（主题 + 画幅/张数 + 风格/配色 + 主副标题与要点文案）；或
    - 用户明确要求按指定参数直接生成（例如“就用 X 预设、Y 色板、标题写 Z，直接出图”）。

    返回 `need_clarification` 时，`reply_message` 已包含「建议默认方案」与 1~5 个带快捷选项的关键追问，
    `questions` 字段给出结构化槽位（slot/label/options/detected），`missing_slots` 为待确认槽位名称。
    用户回复后，用同一 `session_id` 再次调用；返回 `ready` 时，`refined_prompt` 为完整的结构化 Brief
    （页数/逐页角色/字号层级/降噪规则/素材处理/禁用词合规红线/机器可读槽位），直接传给 `create_design_task` 即可。

    参数：
      - user_message: 用户的原始设计想法，或对上一轮 A/B/C 选择题的回复（如 "1A，2A，主标题写..." 或 "随便，你帮我定"）。
      - session_id: 会话 ID（第 1 轮留空，第 2 轮传入上一轮返回的 session_id）。
      - files: 可选本地素材文件路径列表。
      - brand_kit_id: 可选品牌资产库 ID（来自 list_brand_kits），传入后 Brief 会自动锁定品牌色板、字体与署名。
    """
    base_url = _engine_url()
    payload = {
        "message": user_message,
        "session_id": session_id or "",
        "files": files or [],
        "brand_kit_id": brand_kit_id or "",
    }
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(f"{base_url}/consult", json=payload)
            resp.raise_for_status()
            return resp.json()
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return _connection_error_payload(base_url)
    except httpx.HTTPStatusError as exc:
        return _http_error_payload(exc)


@mcp.tool()
async def create_design_task(
    preset_id: str,
    prompt: str,
    files: list[str] | None = None,
    brand_kit_id: str = "",
) -> dict[str, Any]:
    """提交一个异步商业视觉设计任务，毫秒级返回 task_id。

    【调用前置要求】
    若用户需求简短/模糊、缺少核心文案或风格配色，必须先调用 `consult_design_brief` 完成需求收敛，
    再把返回的 `refined_prompt` 作为本工具的 `prompt` 传入。
    仅当用户已给出完整 Brief（主题 + 画幅/张数 + 风格/配色 + 主副标题与要点文案），或明确要求按指定参数直接生成时，才可直接调用本工具。

    参数：
      - preset_id: 从 list_design_presets 获取的预设 ID（如 "social_xhs_cover"、"ecom_product_hero"、"office_ppt_beautify"）。
      - prompt: 用户的完整设计需求描述（建议包含主题、受众、核心卖点或配色偏好）。
      - files: 可选本地图片路径列表（例如电商主图所需的本地商品图绝对路径）。
      - brand_kit_id: 可选品牌资产库 ID（来自 list_brand_kits）；传入后会自动锁定品牌色板、字体、Logo 与页脚署名，适合老客户一键复用品牌规范。
    返回：包含 task_id 与初始 status（pending），随后请轮询 get_design_status。
    """
    base_url = _engine_url()
    payload = {
        "preset_id": preset_id,
        "prompt": prompt,
        "files": files or [],
        "brand_kit_id": brand_kit_id or "",
    }
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(f"{base_url}/tasks", json=payload)
            resp.raise_for_status()
            return resp.json()
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return _connection_error_payload(base_url)
    except httpx.HTTPStatusError as exc:
        return _http_error_payload(exc)


@mcp.tool()
async def get_design_status(task_id: str) -> dict[str, Any]:
    """查询指定视觉设计任务的实时状态与执行结果。

    参数：
      - task_id: 由 create_design_task 返回的任务 ID。
    返回字段说明：
      - status: 任务状态（pending | running | need_input | done | failed）。
      - version: 当前已渲染成品版本号（1, 2, ...）。
      - clarify_question: 当 status 为 need_input 时，需要向用户追问的具体问题。
      - output_file: 当 status 为 done 时，最新高清 PNG 成品的本地绝对路径。
      - critic_report: VLM 视觉质检报告。
      - design_json: 当前生效的结构化设计规范。
    """
    base_url = _engine_url()
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(f"{base_url}/tasks/{task_id}")
            resp.raise_for_status()
            return resp.json()
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return _connection_error_payload(base_url)
    except httpx.HTTPStatusError as exc:
        return _http_error_payload(exc)


@mcp.tool()
async def reply_design_task(
    task_id: str,
    answer: str,
    files: list[str] | None = None,
) -> dict[str, Any]:
    """对已有设计任务进行多轮交互：回答系统追问，或对已生成成品下发局部微调指令。

    重要规则：只要是在同一作品上修改标题、副标题、配色、卖点或替换商品图，必须调用本工具（严禁重新调用 create_design_task 丢失上下文）。
    参数：
      - task_id: 目标任务 ID。
      - answer: 补充信息或局部修改指令（例如“把主标题改为‘2026 效率翻倍神器’，配色换成黑金高级感”）。
      - files: 可选新增或替换的本地图片路径列表。
    提交后请再次轮询 get_design_status 直到新版本状态变为 done。
    """
    base_url = _engine_url()
    payload = {
        "answer": answer,
        "files": files or [],
    }
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(f"{base_url}/tasks/{task_id}/reply", json=payload)
            resp.raise_for_status()
            return resp.json()
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return _connection_error_payload(base_url)
    except httpx.HTTPStatusError as exc:
        return _http_error_payload(exc)


@mcp.tool()
async def repurpose_design(
    task_id: str,
    target_formats: list[str],
) -> dict[str, Any]:
    """一稿多端尺寸裂变：基于已完成任务锁定同一套视觉 DNA 与文案，按目标画幅重构版式并打包为 .zip。

    参数：
      - task_id: 已处于 done 状态的原设计任务 ID。
      - target_formats: 目标尺寸规格列表，支持常用代号 ["xhs_3_4", "wechat_16_9", "moments_1_1", "douyin_9_16"] 或自定义 "WxH"（如 ["1200x1600"]）。
    返回：新生成的裂变任务 task_id、各规格 PNG 路径列表与打包后的 zip_path。
    """
    base_url = _engine_url()
    payload = {"target_formats": target_formats}
    try:
        async with httpx.AsyncClient(timeout=600.0) as client:
            resp = await client.post(f"{base_url}/tasks/{task_id}/repurpose", json=payload)
            resp.raise_for_status()
            return resp.json()
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return _connection_error_payload(base_url)
    except httpx.TimeoutException as exc:
        return {
            "ok": False,
            "source_task_id": task_id,
            "error": f"多端裂变请求等待超时（{exc}），服务端可能仍在后台继续处理。",
            "hint": f"请访问 {base_url}/gallery 或调用 {base_url}/api/gallery/tasks 查看源任务 {task_id} 的新裂变任务状态。",
        }
    except httpx.HTTPStatusError as exc:
        return _http_error_payload(exc)


@mcp.tool()
async def download_design_asset(task_id: str, output_path: str) -> dict[str, Any]:
    """将已完成任务的最新成品（支持 .png/.zip/.pptx/.pdf/.mp4/.md）拉取并保存到指定本地路径。

    参数：
      - task_id: 已处于 done 状态的任务 ID。
      - output_path: 本地目标保存路径或目录（例如 "D:/outputs/video_ad.mp4" 或 "D:/outputs/suite.zip"）。
    """
    base_url = _engine_url()
    target = Path(output_path).resolve()
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.get(f"{base_url}/tasks/{task_id}/download")
            resp.raise_for_status()
            if target.exists() and target.is_dir():
                cd = resp.headers.get("content-disposition", "")
                filename = f"{task_id}.bin"
                if "filename=" in cd:
                    filename = cd.split("filename=", 1)[1].strip().strip('"').strip("'")
                target = (target / filename).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(resp.content)
            return {
                "ok": True,
                "task_id": task_id,
                "saved_to": str(target),
                "content_type": resp.headers.get("content-type", ""),
                "bytes": len(resp.content),
            }
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return _connection_error_payload(base_url)
    except httpx.HTTPStatusError as exc:
        return _http_error_payload(exc)


if __name__ == "__main__":
    mcp.run(transport="stdio")
