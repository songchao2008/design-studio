请完整阅读当前项目根目录下的 `SPEC.md`，并作为资深全栈与 AI Agent 架构师，帮我在当前目录**从零到一完整搭建并验证整套“商业级视觉生产引擎（Design Studio Engine）”**。

请严格按照以下 6 个阶段依次推进，**不要跳过任何文件，不要使用省略号占位，所有代码必须完整可运行**；每完成一个阶段请自行做语法或脚本校验，确保无报错后再进入下一阶段：

### 阶段 1：工程骨架、配置与 SQLite 状态层
1. 按 `SPEC.md` 目录结构创建所有文件夹与 `__init__.py`。
2. 生成 `requirements.txt`（包含 `fastapi`, `uvicorn`, `pydantic`, `pyyaml`, `jinja2`, `playwright`, `openai`, `httpx`, `typer`, `mcp`, `python-dotenv`, `aiosqlite`, `pillow`）和 `.env.example`（包含 `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `VLM_BASE_URL`, `VLM_API_KEY`, `VLM_MODEL`, `IMAGE_API_KEY`, `USE_MOCK_IMAGE=true`, `DESIGN_ENGINE_URL=http://127.0.0.1:8765`）。
3. 编写 `core/config.py`（读取 `.env`，使用 `pathlib.Path` 严格兼容 Windows 路径，自动创建 `outputs/` 目录）。
4. 编写 `core/database.py`（基于 `aiosqlite` 实现 `tasks` 表的初始化与异步增删改查，所有中文读写强制 `encoding="utf-8"`）。

### 阶段 2：预设注册表、商业级 HTML 模板与 Playwright 渲染器
1. 在 `presets/` 下创建 3 个完整的 YAML 预设：
   - `social_xhs_cover.yaml`（自媒体营销 - 小红书高点击封面，900x1200）
   - `ecom_product_hero.yaml`（电商设计 - 高转化商品主图，1200x1600，支持传入本地商品图）
   - `office_ppt_beautify.yaml`（办公设计 - 商业汇报 PPT 封面/观点页，1920x1080）
   每个 YAML 必须包含 `id`, `category`, `name`, `engine`, `description`, `canvas`, `template`, `system_prompt`（严格定义 LLM 需输出的 Design JSON 结构与配色 Token）。
2. 在 `renderers/templates/` 下编写 3 套高审美商业级 HTML+CSS 模板（`xhs_cover_01.html`, `ecom_hero_01.html`, `ppt_slide_01.html`）：
   - 具备清晰的商业排版层级（眉标、主标、副标、卖点胶囊）、柔和光晕/几何装饰与安全留白，字体回退链为 `"PingFang SC", "Microsoft YaHei", "Noto Sans SC", sans-serif`。
   - `ecom_hero_01.html` 支持将本地商品图转为 base64 data URL 嵌入并呈现自然投影。
3. 编写 `renderers/html_renderer.py`：使用 Jinja2 渲染模板，通过 Playwright 异步启动 Chromium，按 `canvas` 尺寸与 `device_scale_factor=2` 导出高清 PNG。

### 阶段 3：模型适配层与 VLM 视觉质检闭环
1. 编写 `providers/llm_provider.py`：封装异步 OpenAI 兼容客户端，实现 `generate_design_json`，内置 JSON 清洗（自动去除 markdown 代码块标记）与解析失败自动重试 1 次的逻辑；若未配置 `LLM_API_KEY`，提供优雅的 Mock Design JSON 降级返回，确保本地无 Key 也能跑通端到端测试。
2. 编写 `providers/image_provider.py`：封装背景生图与商品抠图接口，当 `USE_MOCK_IMAGE=true` 时返回本地占位/渐变素材，预留标准接口方便后续接入 Flux/即梦/RMBG。
3. 编写 `core/critic.py`：实现 `inspect_design(image_path, current_design_json)`，将渲染好的 PNG 转 base64 发给 VLM 检查文字溢出、对比度与排版拥挤度，返回 `{"passed": bool, "feedback": str, "patch": dict}`；若未配置 `VLM_API_KEY` 则自动降级放行（`passed=True`）。

### 阶段 4：任务调度器与 FastAPI 异步网关
1. 编写 `core/orchestrator.py`：
   - 动态扫描加载 `presets/*.yaml`。
   - 实现 `execute_task(task_id, instruction, files, is_revision)`：更新状态为 `running` → 若非修改指令且 `instruction` 少于 4 个字则置为 `need_input` 并写入 `clarify_question` → 调用 `llm_provider` 生成或局部更新 Design JSON → 调用 `html_renderer` 渲染并执行最多 2 轮 `critic` 质检修正闭环 → 更新数据库 `status="done"`、`version += 1`、`output_file` 与 `critic_report`。
2. 编写 `core/server.py`：实现 `SPEC.md` 中的 5 个标准 REST API（`GET /presets`, `POST /tasks`, `GET /tasks/{task_id}`, `POST /tasks/{task_id}/reply`, `GET /tasks/{task_id}/download`），使用 `BackgroundTasks` 异步执行任务，启动时自动初始化 SQLite。

### 阶段 5：双端接入壳（CLI + MCP Server）与 `SKILL.md`
1. 编写 `adapters/cli/dkit.py`（Typer + httpx）：实现 `presets`, `create`, `status`, `reply`, `download` 5 个子命令，输出格式化 UTF-8 JSON；后端未启动时给出清晰的中文启动提示。
2. 编写 `adapters/mcp/mcp_server.py`（FastMCP）：暴露 5 个与 CLI 完全对称的 MCP Tool，并编写详尽的中文 docstring。
3. 编写 `adapters/SKILL.md`：严格规范宿主 AI（WorkBuddy / Cursor）按“查 presets → create → 轮询 status（遇 need_input 追问）→ 汇报结果与质检报告 → 局部修改走 reply → 确认后 download”的闭环执行。

### 阶段 6：端到端验收测试、一键脚本与云端 Dockerfile
1. 编写 `tests/test_e2e.py`：跑通完整闭环（查 presets → 创建小红书封面任务 → 轮询直到 done → 调用 reply 修改主标题和配色 → 轮询直到 v2 done → 验证两版 PNG 均存在且大小 > 20KB）。
2. 编写 Windows 一键启动脚本 `start.bat`（启动 uvicorn 监听 8765 端口并打印接入提示）。
3. 编写云端部署 `Dockerfile`（基于 `python:3.11-slim`，内置安装 Playwright Chromium 及 `fonts-noto-cjk` 中文字体，暴露 8765 端口）。

### 最终验收要求
请现在开始执行。全部代码编写完成后，自动安装所需依赖（如环境允许）并运行 `tests/test_e2e.py`，将最终的目录清单、测试结果以及下一步启动方式汇总汇报给我。