# Design Studio Engine

一个面向商业化交付的全栈 **AI 设计工作室引擎**。支持从自然语言需求澄清、自由代码排版（HTML/CSS/SVG + Playwright 2x 高清渲染）、双层原生可编辑 PPT 生成、离线 ECharts 数据可视化，到一稿多端尺寸裂变、表格批量生图与本地 Web 画廊管理的全链路自动化生产。

---

## 核心特性

### 1. 自由创意排版与 VLM 视觉自愈
* **自由代码画布**：突破传统固定模板限制，由大模型按美学原则动态生成 HTML/CSS/SVG，通过 Playwright 渲染 2x Retina 级高清成图。
* **VLM 质检与 Surgical Patch**：内置视觉大模型（VLM）自动审查构图、文字遮挡与留白，支持局部精准补丁修复与多轮 `reply` 迭代改稿。
* **图文深度混排**：自动规划画面视觉槽位（`image_slots`），优先融合用户实拍图（支持可选 `rembg` 自动抠图），或在无原图时自动生成无文字高质感摄影配图无缝嵌入。

### 2. 发布会级双层可编辑 PPT + 离线 ECharts
* **双层剥离架构（Hybrid Freeform）**：将复杂视觉排版、渐变光影、摄影配图与矢量图形渲染为高清无字底图，同时精准提取文字坐标与样式，导出为 **100% 原生可编辑文本框**的 `.pptx` 文件。
* **离线真实数据图表**：内置官方 `echarts.min.js`（5.5.1），遇到营收增长、占比分布等数据时自动渲染高精度 SVG 图表；坐标轴与刻度完整保留在底图层，外侧标题与商业结论保持原生可编辑。

### 3. 品牌资产库与商用免版权字体
* **Brand Kit（品牌规范锁死）**：通过 `brand_kits/*.yaml` 管理客户专属色板（HEX）、字体、Logo（SVG/PNG）、文案口吻与页脚署名，实现跨任务、多账号的长期视觉统一。
* **离线可商用中文字体**：内置一键脚本拉取开源可商用字体（得意黑 `SmileySans`、霞鹜文楷 `LXGWWenKai`、思源黑体 `SourceHanSansSC`），通过本地文件协议离线注入 Chromium，零版权风险。

### 4. 规模化交付与本地 Web 画廊
* **一稿多端尺寸裂变（Repurpose）**：锁定已定稿任务的视觉 DNA、文案与配图，一键重构构图并批量输出小红书（3:4）、公众号（16:9）、朋友圈（1:1）、抖音（9:16）及自定义尺寸 `.zip` 交付包。
* **CSV / Excel 表格批量生图**：上传商品或活动数据表（单次默认上限 30 行），首行锁死统一母版并过 VLM 质检后批量渲染，自动输出编号 PNG 与 `manifest.json`。
* **本地可视化画廊（`/gallery`）**：零前端构建依赖的轻量画廊，支持按预设/引擎筛选、关键词搜索、`v1/v2` 历史版本对比、多页套图预览、一键下载产物及复制 `task_id`。

---

## 项目架构

```text
design-studio/
├── adapters/
│   ├── cli/dkit.py           # 命令行交付工具（create / reply / repurpose / brand-kits）
│   ├── mcp/mcp_server.py     # MCP 服务端（暴露 8 个核心设计工具）
│   └── SKILL.md              # Agent 技能调用规范
├── assets/
│   ├── fonts/                # 离线商用字体目录（通过 scripts/download_free_fonts.py 拉取）
│   └── js/echarts.min.js     # 离线 ECharts 5.5.1 图表库
├── brand_kits/               # 品牌资产配置（YAML + Logo 素材）
├── core/
│   ├── server.py             # FastAPI 后端服务（REST API + /gallery）
│   ├── orchestrator.py       # 任务生命周期与轨道路由中枢
│   ├── tracks/               # 模块化执行轨道（Mixin）
│   │   ├── creative_mixin.py # 单页自由创意 / 多页套图轨
│   │   ├── ppt_mixin.py      # 混合自由轨 PPT / 传统多页导出
│   │   ├── scale_mixin.py    # 一稿多端裂变 / 表格批量生图轨
│   │   ├── media_mixin.py    # 配图准备 / Brand Kit 注入 / VLM 自愈
│   │   └── template_mixin.py # 传统模板轨 / 原子修图 / 视频与专家团委托
│   ├── consultant.py         # 交互式设计 Brief 顾问
│   ├── brand_kit.py          # 品牌资产管理与注入引擎
│   ├── critic.py             # VLM 视觉质检器
│   ├── doc_parser.py         # 文档与 CSV/Excel 表格解析器
│   └── database.py           # SQLite 任务与版本持久化
├── providers/
│   ├── llm_provider.py       # 大模型统一客户端与重试清洗
│   ├── prompts/              # 分领域 System Prompt（freeform / ppt / scale）
│   ├── llm_mock_data.py      # 离线兜底 Mock 数据
│   ├── image_provider.py     # AI 生图与抠图（rembg / OpenCV）
│   ├── vlm_provider.py       # 视觉大模型审查接口
│   ├── audio_provider.py     # 配音与 BGM 混音
│   └── video_provider.py     # 视频生成与处理
├── renderers/
│   ├── html_renderer.py      # Playwright 离线渲染、字体/ECharts 注入与双层文字提取
│   ├── pptx_renderer.py      # 原生 PPTX 与混合双层 PPTX 组装
│   ├── font_manager.py       # 本地字体扫描与 @font-face 生成
│   └── export_renderer.py    # PDF / ZIP 打包导出
├── presets/                  # 21 套开箱即用的业务场景 YAML 预设
├── web/gallery.html          # 本地 Web 画廊单页应用
└── scripts/
    └── download_free_fonts.py# 一键下载免费可商用中文字体
```

---

## 快速开始

### 1. 环境准备

```bash
git clone https://github.com/songchao2008/design-studio.git
cd design-studio

# 安装 Python 依赖
pip install -r requirements.txt

# 安装 Playwright Chromium 渲染内核
playwright install chromium
```

*(可选)* 如需高精度人像/商品自动抠图，可额外安装：
```bash
pip install rembg onnxruntime
```

### 2. 配置环境变量

复制 `.env.example` 为 `.env`，并填入你的大模型 / 生图 / VLM API Key：

```bash
cp .env.example .env
```

### 3. 拉取离线商用字体（推荐）

```bash
python scripts/download_free_fonts.py
```

### 4. 启动服务

Windows 用户可直接双击或运行：
```powershell
start.bat
```

或使用命令手动启动（默认监听 `8765` 端口）：
```bash
uvicorn core.server:app --host 127.0.0.1 --port 8765
```

启动后访问本地画廊：**`http://127.0.0.1:8765/gallery`**

### Docker 部署

```bash
docker build -t design-studio .
docker run -d -p 8765:8765 --env-file .env -v $(pwd)/outputs:/app/outputs design-studio
```

---

## 使用方式

### 1. CLI 命令行（`dkit`）

```bash
# 查看可用品牌资产
python adapters/cli/dkit.py brand-kits

# 携带品牌规范生成自由排版海报
python adapters/cli/dkit.py create --preset freeform_design --brand-kit demo_coffee --prompt "手冲精品咖啡新品上市海报"

# 一稿多端尺寸裂变（输出 16:9 公众号头图 + 1:1 朋友圈方图）
python adapters/cli/dkit.py repurpose <task_id> -f wechat_16_9 -f moments_1_1

# CSV / Excel 表格批量生图
python adapters/cli/dkit.py create --preset batch_data_design --prompt "暖白极简电商主图系列" --files ./products.csv
```

### 2. MCP 协议接入（Cursor / Antigravity / Claude Desktop）

在你的 MCP 客户端配置文件中添加 `design-studio` 服务（确保后台 `8765` 端口服务已启动）：

```json
{
  "mcpServers": {
    "design-studio": {
      "command": "python",
      "args": ["<你的项目绝对路径>/adapters/mcp/mcp_server.py"]
    }
  }
}
```

内置 **8 个 MCP 工具**，覆盖从需求梳理到批量交付的全流程：
* **需求与资产查询**：设计顾问多轮澄清（`consult_design_brief`）、预设列表查询、品牌资产库查询（`list_brand_kits`）
* **任务生产与迭代**：创建设计任务（`create_design_task`）、多轮修改与局部精修、任务状态与产物查询
* **规模化交付**：一稿多端尺寸裂变（`repurpose_design`）等

---

## 内置预设一览（21 套）

* **自由创意与社媒**：`freeform_design`、`social_carousel_suite`、`social_xhs_cover`、`social_info_card`、`style_clone`
* **办公与数据演示**：`office_doc_to_ppt`（混合自由轨 + ECharts）、`office_ppt_beautify`
* **电商与批量营销**：`batch_data_design`、`ecom_product_hero`、`ecom_selling_points`、`marketing_promo_poster`
* **原子修图工具**：`img_cutout_whitebg`、`img_remove_watermark`、`img_smart_crop`
* **多智能体专家团**：`team_brand_marketing_kit`、`team_ecom_competitor_suite`
* **短视频与音频**：`video_product_ad`、`video_prompt_director`、`video_auto_subtitle`、`video_voiceover_dub`、`video_bgm_mix`
