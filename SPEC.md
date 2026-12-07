# 商业级视觉生产引擎（Design Studio Engine）开发规格书

## 1. 系统定位与核心架构
打造一套对标美图设计室 CLI 模式的**商业级视觉成品生产体系**，采用**“一核双壳 + 预设注册表”**架构：
* **薄壳调度**：CLI（`dkit`）与 MCP Server 仅暴露 5 个通用原子接口，不写死任何具体设计功能，极省 Token。
* **配置驱动**：所有垂直设计场景（自媒体封面、电商主图、PPT 美化、海报、原子修图等）全部抽象为 `presets/*.yaml` 配置文件。后续新增功能只需加 YAML 和模板，无需修改核心代码。
* **确定性渲染**：严格禁止生图模型直接绘制中文字。采用 **“LLM 策划输出 Design JSON → 生图/抠图管线生成纯视觉素材 → Playwright 无头浏览器渲染商业 HTML/CSS 模板 → VLM 视觉质检自动修正”** 闭环，确保文字锐利、排版严丝合缝。
* **多轮迭代状态机**：支持异步长任务、需求不足时挂起追问（`need_input`），以及成品生成后的多轮局部微调（`reply`）。

---

## 2. 技术栈选型
* **后端核心**：Python 3.11+、FastAPI、Uvicorn、Pydantic v2、PyYAML、SQLite（`aiosqlite` 异步持久化）
* **渲染引擎**：Jinja2 + HTML5/CSS3 + Playwright（Chromium，2x 高清截图导出 PNG）
* **模型接入**：统一采用 OpenAI 兼容 SDK（`openai` 异步客户端），通过 `.env` 自由切换 DeepSeek / Gemini / Qwen-VL / Flux 等供应商
* **双端接入**：CLI 使用 `Typer` + `httpx`；MCP 使用官方 `mcp`（FastMCP）

---

## 3. 标准目录结构
```text
design-studio-engine/
├── SPEC.md                     # 本开发规格书
├── requirements.txt            # Python 依赖
├── .env.example                # 环境变量模板
├── Dockerfile                  # 云端一键部署镜像（内置中文字体与 Chromium）
├── start.bat                   # Windows 一键启动脚本
├── core/
│   ├── __init__.py
│   ├── config.py               # 配置加载与路径初始化
│   ├── database.py             # SQLite 任务状态异步持久化
│   ├── server.py               # FastAPI 异步任务网关
│   ├── orchestrator.py         # 任务调度器（分发与执行流水线）
│   └── critic.py               # VLM 视觉质检闭环（审图 -> JSON 修正补丁 -> 重绘）
├── providers/
│   ├── __init__.py
│   ├── llm_provider.py         # 文本策划大模型（OpenAI 兼容）
│   ├── vlm_provider.py         # 多模态审图模型
│   └── image_provider.py       # 生图/抠图适配器（支持 Mock 模式与真实 API 切换）
├── renderers/
│   ├── __init__.py
│   ├── html_renderer.py        # Playwright 高清渲染器
│   └── templates/              # 商业级 HTML/CSS 模板库
│       ├── xhs_cover_01.html   # 小红书高点击封面（900x1200）
│       ├── ecom_hero_01.html   # 电商高转化主图（1200x1600，支持商品图合成）
│       └── ppt_slide_01.html   # 商业汇报 PPT 封面/内容页母版（1920x1080）
├── presets/                    # 场景预设注册表（YAML）
│   ├── social_xhs_cover.yaml
│   ├── ecom_product_hero.yaml
│   └── office_ppt_beautify.yaml
├── adapters/
│   ├── cli/
│   │   └── dkit.py             # 本地命令行工具
│   ├── mcp/
│   │   └── mcp_server.py       # FastMCP 服务端
│   └── SKILL.md                # 挂载给 WorkBuddy / Cursor 的技能说明书
├── outputs/                    # 生成成品目录
└── tests/
    └── test_e2e.py             # 端到端自动化验证脚本
```

---

## 4. 核心接口契约（REST API / CLI / MCP 100% 对称）

| 接口能力 | HTTP 路由 | CLI 命令 (`dkit.py`) | MCP Tool (`mcp_server.py`) | 功能说明 |
| :--- | :--- | :--- | :--- | :--- |
| **列出预设** | `GET /presets?category=` | `presets [--category]` | `list_design_presets` | 返回可用预设 ID、分类、名称、描述与所需输入 |
| **创建任务** | `POST /tasks` | `create -p <id> -m <prompt> [-f <files>]` | `create_design_task` | 提交设计需求，毫秒级返回 `task_id` |
| **查询状态** | `GET /tasks/{task_id}` | `status <task_id>` | `get_design_status` | 返回 `status`（`pending`/`running`/`need_input`/`done`/`failed`）、追问问题、质检报告与产物路径 |
| **多轮交互** | `POST /tasks/{task_id}/reply` | `reply <task_id> -a <answer>` | `reply_design_task` | 回答追问，或在 `done` 状态下发局部修改指令（保持上下文重绘） |
| **下载成品** | `GET /tasks/{task_id}/download` | `download <task_id> -o <path>` | `download_design_asset` | 按需将高清 PNG 拉取到本地指定路径 |

---

## 5. 数据库表结构（SQLite `tasks` 表）
* `task_id` (TEXT PRIMARY KEY)
* `preset_id` (TEXT NOT NULL)
* `status` (TEXT NOT NULL): `pending` | `running` | `need_input` | `done` | `failed`
* `version` (INTEGER DEFAULT 1)
* `history_json` (TEXT): 记录多轮对话与修改指令
* `design_json` (TEXT): 当前生效的结构化设计规范
* `output_file` (TEXT): 最新渲染成品的本地路径
* `clarify_question` (TEXT): 状态为 `need_input` 时的追问内容
* `critic_report` (TEXT): VLM 视觉质检反馈
* `error` (TEXT): 失败时的异常堆栈或原因
* `created_at` / `updated_at` (TEXT)

---

## 6. 挂载到 WorkBuddy / Cursor 的方式

### 方式 A：CLI + Skill 模式（推荐，极省 Token）
将 `adapters/SKILL.md` 的内容添加到 WorkBuddy 的应用指令或 Cursor 的 `.cursorrules` 中，指定 `dkit.py` 的本地路径即可。

### 方式 B：MCP Server 模式（跨客户端通用）
在 Cursor / 客户端的 MCP 配置中加入：
```json
{
  "mcpServers": {
    "design-studio": {
      "command": "python",
      "args": ["<你的项目绝对路径>\\adapters\\mcp\\mcp_server.py"],
      "env": {
        "DESIGN_ENGINE_URL": "http://127.0.0.1:8765"
      }
    }
  }
}
```