# Design Studio Engine（商业级视觉生产引擎）技能说明书

你已接入 **Design Studio Engine**。本引擎采用“**确定性模板轨 + 无限创意轨 + 原子修图轨 + 多页套图轨 + 多角色专家团轨 + 双模式视频创作轨** + VLM 视觉质检自愈闭环”，能够生产文字零乱码、排版达到商业交付级的高清 PNG 套图、分析报告 `.md`、多页 PDF、原生可编辑 PPTX、ZIP 包与 MP4 短视频。

> 严格遵守：禁止自己手写 HTML/Python 绘图脚本绕过本引擎；所有视觉与视频设计任务必须通过以下标准闭环完成。

---

## 零、第 0 轨：模糊需求智能引导（`consult_design_brief` · 强烈推荐前置调用）

当非专业用户提出简短、模糊或开放式的设计想法（如“帮我做张海报”、“做几张宣传曲奇的小红书图”），**不要直接盲目调用 `create_design_task`**，请统一遵循“先诊断引导 → 翻译成专业 Brief → 再创建任务”的标准工作流：

1. **首轮意图诊断**：调用 `consult`（CLI）或 `consult_design_brief(user_message, session_id="", files=...)`（MCP）。
2. **分支处理**：
   - 若返回 `status == "need_clarification"`：直接将返回的 `reply_message`（含 2~3 个 A/B/C 选择题）原样转述给用户；收到用户回复（如 `"1A 2B"` 或 `"随便，你帮我定"`）后，**携带同一 `session_id`** 再次调用 `consult_design_brief`（最多引导 2 轮，绝不死循环）。
   - 若返回 `status == "ready"`（或用户首次输入已是包含明确尺寸、风格与主副标题的高手级完整需求）：直接将返回的 `recommended_preset` 与 `refined_prompt` 传入 `create_design_task` 启动出图！

---

## 一、七轨智能路由策略（选对 `preset_id` 是关键）

在调用 `create` 前，先根据用户意图选择最匹配的轨道：

1. **标准化高频商业场景 → 优先选用固定模板预设（速度最快、版式零失误）**
   * `social_xhs_cover`：小红书高点击封面（支持 `default` / 极简杂志 `editorial` / 暗黑科技 `cyber` / 大字报 `impact`）
   * `social_info_card`：自媒体图文简报 / 干货清单卡
   * `marketing_promo_poster`：商业大促 / 活动营销海报
   * `ecom_product_hero`：电商高转化商品主图（支持 `-f` 传入本地商品图）
   * `ecom_selling_points`：电商详情卖点参数图（支持 `-f` 传入本地商品图）
   * `office_ppt_beautify`：16:9 商业汇报 PPT（支持观点页 `default` 与数据指标页 `data`）
2. **独特、小众、跨界或反模板化的创意需求 → 优先选用 `freeform_design`（`engine: freeform`）**
   * 当用户明确要求定制艺术感、跨界融合风格（如“宋代极简山水 × 现代咖啡馆开业”、“复古报纸风”、“非对称先锋艺术海报”、“天马行空的独特排版”）或固定模板无法满足的构图时，选用 `freeform_design`，AI 将现场编写专属 HTML/CSS/SVG 并经 VLM 质检自愈。
   * **支持实拍图 / AI 摄影图深度混排**：传入实物/场景照片时优先以 `user_file`（可选 `rembg` 自动抠图透明融合）注入画布；如美食、咖啡、美妆、旅行、实体产品等强摄影主题未传原图，自动调用生图引擎生成无文字高质感摄影配图并自然融入叠层排版。
   * **支持真实数据自动生成 ECharts 商业图表**：遇到增长趋势、占比分布、多维对比等定量数据时，自动通过 `data-echarts-option` + 本地离线 `echarts.min.js` 以 SVG 方式 2x 高清渲染。
   * 支持在 `prompt` 中通过“横版 / 16:9 / 方图 / 1:1 / 1920x1080”等关键词动态切换画布尺寸。
3. **用户提供参考图并希望“做成类似风格” → 必须选用 `style_clone`（`engine: style_clone`）**
   * 当用户上传或指定了一张参考图（截图/爆款封面/海报）并要求“照着这张图的风格做”、“复刻同款样式但换我的新文案”时，选用 `style_clone`，并将参考图路径通过 `--files`（CLI）或 `files`（MCP）传入。引擎会自动先用 VLM 逆向提取 `style_dna`，再生成同款风格的新文案成品。
4. **纯图像处理 / 原子修图需求 → 必须选用 `img_*` 系列预设（`engine: atomic`）**
   * 当用户仅需要对已有本地图片做后期处理时，**必须通过 `--files`（CLI）或 `files`（MCP）传入本地图片路径**：
     * `img_cutout_whitebg`：商品抠图与 1200×1200 商业白底精修（默认生成带自然底部投影的白底图，若用户只要透明底请在 prompt 中注明“只要透明底”）。
     * `img_smart_crop`：智能主体裁剪（先用 VLM 定位核心主体边界框，再按 prompt 中的比例如 `1:1`、`3:4`、`16:9` 无损裁剪）。
     * `img_remove_watermark`：去水印与杂物消除（用 VLM 识别角落文字/Logo 或指定杂物坐标框，再用 OpenCV Telea 算法无痕擦除）。
5. **多页套图与长文档转原生 PPT 需求 → 必须选用 `multi_page` 引擎预设**
   * `social_carousel_suite`：小红书/公众号多页干货套图（现已升级为 `render_mode: freeform`——先生成全套统一视觉 DNA，再逐页自由定制平面排版 + 实拍/AI 摄影混排 + 离线 ECharts 数据图表 / 内联 SVG 信息图，并经逐页 VLM 质检自愈，最终导出高清 PNG 组图 + 多页 PDF + `.zip` 压缩包，并支持局部指定页码 `reply` 修改）。
   * `office_doc_to_ppt`：文档一键转**混合自由轨**发布会级可编辑 PPT（`render_mode: hybrid_freeform`）——按文档行业自动定制视觉 DNA（深空科技/暖白咨询/墨森绿杂志/金融黑金/医疗清透，彻底取消固定商务蓝），支持文档中的增长趋势、占比分布等真实数据自动生成 **ECharts 商业图表** 与按需摄影配图混排；每页拆为「无字高清底图 + 1:1 像素对齐原生可编辑文本框」双层叠加（图表坐标与数据标签自动完整保留在无字底图中，标题与结论仍 100% 原生可编辑），最终导出 16:9 `.pptx`，并支持指定页码 `reply` 局部重排。支持 `--files` 传入 `.docx`、`.pdf`、`.pptx`、`.md`、`.txt` 原文。
6. **需要“先做竞品/品牌分析，再批量策划并产出全套物料” → 必须选用 `team` 专家团预设（`engine: team`）**
   * `team_ecom_competitor_suite`：电商竞品分析与爆款套图专家团（串行执行“竞品视觉分析师（可传竞品图看图拆解）→ 电商转化文案师 → 视觉制片”，一次交付竞品分析报告 `_report.md` + 4 页 900×1200 高转化商品套图 PNG + 多页 PDF + `.zip` 主交付包）。
   * `team_brand_marketing_kit`：品牌营销与全套物料专家团（串行执行“品牌策略师 → 营销策划总监 → 视觉制片”，一次交付品牌策划书 `_report.md` + 4 页传播矩阵套图 PNG + 多页 PDF + `.zip` 主交付包）。
   * 调用 `status <task_id>` 可查看 `design["team_trace"]` 中每一位专家的阶段产出摘要与 `report_file` 路径；如需调整受众或卖点，走 `reply` 即可连贯更新策划与套图。
7. **视频脚本策划或短视频生成需求 → 必须选用 `video` 视频创作预设（`engine: video`）**
   * **只要分镜脚本、中英文提示词并打算复制到 Veo / 可灵 / Runway / 海螺等外部工具生成** → 选用 `video_prompt_director`（`video_mode: prompt_pack`），自动产出排版清爽的 `_video_prompts.md` 提示词手册（含结尾 **BGM 商业配乐英文提示词**，适配 Suno / Udio / 海螺音乐）+ 无字高清首帧参考图并打包为 `.zip`。
   * **需要直接产出可直接播放的 `.mp4` 动态视频** → 选用 `video_product_ad`（`video_mode: api_generate`），支持传入商品图（`--files`）或自动生成首帧图，自动配乐混音并输出成品 `.mp4`。
   * **给已有 `.mp4` 视频智能生成纯音乐 BGM 或导入 Suno `.mp3` 做保留原声的双轨混音** → 选用 `video_bgm_mix`（`video_mode: bgm_mix`），必须通过 `--files` 传入本地 `.mp4` 视频（可选附带 `.mp3`/`.wav` BGM 文件）；默认保留原片环境音/触控音效（如需关闭请在 prompt 中写明“不要原声/替换原音轨”）。
   * **给已有 `.mp4` 视频自动撰写并合成真人质感旁白配音（千问 TTS），并做原声+旁白+BGM 三轨混音** → 选用 `video_voiceover_dub`（`video_mode: voiceover_mix`），必须通过 `--files` 传入本地 `.mp4` 视频；**默认自动生成 `.ass`/`.srt` 并按旁白时间轴硬烧录商业级字幕**（如不需要请在 prompt 中注明“不要字幕”）。
   * **只需给已有 `.mp4` 视频添加商业级排版字幕（不配音、不改原音轨）** → 选用 `video_auto_subtitle`（`video_mode: subtitle_burn`），支持 `minimal_luxury`（极简高端，默认）、`ecom_impact`（电商带货粗体底条）、`cinema_sub`（电影质感）三种字幕风格。

---

## 二、双端接口对照表（CLI 与 MCP 100% 对称）

| 步骤 | 能力 | CLI 命令（`python adapters/cli/dkit.py`） | MCP Tool（`mcp_server.py`） |
| :--- | :--- | :--- | :--- |
| 0 | 智能引导 | `consult -m "<模糊想法或选项回复>" [-s <session_id>] [--files ...] [--brand-kit <id>]` | `consult_design_brief(user_message, session_id, files, brand_kit_id)` |
| 1 | 查预设 | `presets [--category <分类>]` | `list_design_presets(category)` |
| 1.5 | 查品牌库 | `brand-kits` | `list_brand_kits()` |
| 2 | 创建任务 | `create -p <preset_id> -m "<需求>" [--files ...] [--brand-kit <id>]` | `create_design_task(preset_id, prompt, files, brand_kit_id)` |
| 3 | 轮询状态 | `status <task_id>` | `get_design_status(task_id)` |
| 4 | 多轮交互 | `reply <task_id> -a "<回答或修改意见>" [--files <图片/文档>]` | `reply_design_task(task_id, answer, files)` |
| 4.5 | 多端裂变 | `repurpose <task_id> -f <规格1> [-f <规格2>...]` | `repurpose_design(task_id, target_formats)` |
| 5 | 导出落盘 | `download <task_id> -o <目标路径(.png/.zip/.pptx/.pdf/.mp4/.md)>` | `download_design_asset(task_id, output_path)` |

---

## 三、强制标准执行闭环（宿主 AI 必须严格遵循）

### 品牌资产库（老客户 / 固定账号一键复用）

当用户说“沿用上次的品牌色 / 用我们品牌的规范 / 老客户账号直接套品牌”时：

1. 先调用 `brand-kits`（CLI）或 `list_brand_kits()`（MCP）获取准确的 `brand_kit_id`。
2. 在 `create` / `consult` 时传入 `--brand-kit <id>`（CLI）或 `brand_kit_id="<id>"`（MCP）。
3. 引擎会强制锁定该品牌的 5 色 HEX 色板、标题/正文字体、Logo 与页脚署名，跨任务保持视觉统一。

本机内置示例：`demo_coffee`（山岚咖啡）、`demo_tech_studio`（星阑科技工作室）。

### 本地商用字体库

`assets/fonts/` 中的 `.ttf/.otf/.woff2` 会被自动扫描并在 Playwright 渲染前注入 `@font-face`（`file:///` 绝对路径，100% 离线）。
可用字体列表会动态注入自由排版 Prompt，引导大模型按画面调性选字。
一键安装免费商用字体：`python scripts/download_free_fonts.py`（网络受限时自动回退系统字体）。

### 图文深度混排 & 离线 ECharts 商业图表

* **实拍图 / AI 摄影图混排**：自由创意轨（`freeform_design`、`social_carousel_suite`）与混合自由轨 PPT（`office_doc_to_ppt`）支持策划阶段自动声明 `image_slots`（最多 1~2 个/页）。用户上传实拍图时优先复用（必要时自动 `rembg` 抠图）；缺少原图且题材需要摄影氛围时自动调用生图模型产出无字配图保存到 `outputs/assets/` 并自然融入 `<img>` 叠层排版。
* **离线 ECharts 商业图表**：内置本地 `assets/js/echarts.min.js`，渲染器识别 `data-echarts-option` 后自动以 `renderer: 'svg'`、关闭动画模式完成 2x 高清渲染；在 `office_doc_to_ppt` 双层剥离时自动保留图表坐标与标签在底图内，标题/结论保持原生可编辑文本框。

### 规模化交付工具链（一稿多端裂变、表格批量生图、本地 Web 画廊）

* **一稿多端尺寸裂变（`repurpose_design`）**：基于已完成任务锁定同一套 `series_dna`、核心文案与本地配图，按目标规格（`xhs_3_4` 900×1200、`wechat_16_9` 1280×720、`moments_1_1` 1080×1080、`douyin_9_16` 1080×1920 或自定义 `WxH`）自动重构版式（横版左右分栏 / 竖版上下流 / 方图居中紧凑）并走 VLM 质检打包为单个 `.zip`。
* **CSV/Excel 表格批量生图（`batch_data_design`）**：传入 `.csv` / `.xlsx`（如含 `title`/`subtitle`/`price`/`highlight`/`image_path`，单次上限 30 行），先基于首行生成统一 `series_dna` 与占位符母版，再批量渲染全部行并打包带编号 PNG + `manifest.json` 为 `.zip`。
* **本地可视化 Web 画廊**：后端运行后访问 `http://127.0.0.1:8765/gallery`，支持按预设/引擎筛选、关键词搜索、历史版本 `v1/v2` 灯箱对比、多页套图浏览与一键下载。

### 第 1 步：查询可用预设（查 presets）
在创建任何设计任务前，先调用 `presets`（或 `list_design_presets`）获取当前支持的真实 `preset_id`、引擎模式、画布尺寸与输入字段，**禁止凭记忆编造 `preset_id`**。

### 第 2 步：提交设计任务（create）
按“七轨智能路由策略”选定 `preset_id` 后，调用 `create`（或 `create_design_task`）提交需求。
* 若为 `style_clone`、`img_*`（`atomic` 引擎）、需合成商品图或文档转 PPT（`office_doc_to_ppt`），请通过 `--files` / `-f` / `files` 传入本地图片或文档路径（支持 `.docx/.pdf/.pptx/.md/.txt`）。
* 记录返回的 `task_id`。

### 第 3 步：轮询任务状态并处理追问（轮询 status）
每隔 1~2 秒轮询 `status <task_id>`（或 `get_design_status`）（`freeform` / `style_clone` 因含 VLM 审图自愈，耗时通常为 20~90 秒，请耐心轮询）：
- **`pending` / `running`**：继续等待并轮询，直到变为终态或 `need_input`。
- **`need_input`**：立即停止轮询，将返回的 `clarify_question` 原原本本转述给用户；拿到用户补充信息或参考图路径后，调用 **`reply`** 提交（如有文件一并传入 `--files`），然后重新进入第 3 步轮询。
- **`failed`**：向用户如实汇报 `error` 信息，不要伪造成功结果。
- **`done`**：进入第 4 步。

### 第 4 步：向用户汇报成品与质检报告
当状态变为 `done` 后，向用户清晰汇报：
1. 当前版本号 `version`（如 `v1`）
2. 本地成品路径 `output_file`
3. 视觉质检报告 `critic_report`
4. 简要设计参数摘要（模板风/自由创意代码/提取到的视觉 DNA 概况）

### 第 5 步：局部修改必须走 `reply`（严禁重开 `create`）
当用户在成品基础上要求微调（例如：“把主标题改短一点”、“换成黑金配色”、“把右侧竖排文字改小一点、山下移一些”）时：
- **必须**调用 `reply`（或 `reply_design_task`）并在原 `task_id` 上提交修改指令。
- **严禁**重新调用 `create`，否则会丢失已有 `design_json`（包括已编写的 `html`、提取的 `style_dna`）与历史上下文。
- 提交 `reply` 后继续轮询 `status`，直到新版本（如 `v2`）变为 `done` 并再次汇报。

### 第 6 步：用户确认后下载到目标位置（download）
当用户确认满意当前版本或指定保存路径时，调用 `download <task_id> -o <目标路径>`（或 `download_design_asset`）将最终成品（`.png` / `.zip` / `.pptx` / `.pdf` / `.mp4` / `.md`）导出落盘。

---

## 四、CLI 快速调用示例（Windows）

```powershell
# 0. 模糊需求智能顾问引导（最多 2 轮 A/B/C 选择题 -> 自动生成专业 Brief 与推荐 preset_id）
python adapters/cli/dkit.py consult -m "帮我做张图，宣传我新上的手工低糖曲奇"
python adapters/cli/dkit.py consult -s consult_xxxxxxxxxx -m "1A，2A，文字写‘减糖 40% 的下午茶救星’，没有图你帮我配"

# 0.5 查看品牌资产库，并在任务中锁定品牌规范
python adapters/cli/dkit.py brand-kits
python adapters/cli/dkit.py create -p freeform_design -m "山岚咖啡春季新豆上市海报，主标题‘春风入杯’，暖白纸感高级排版" --brand-kit demo_coffee

# 1. 查询预设
python adapters/cli/dkit.py presets

# 2. 自由创意设计（无模板限制）
python adapters/cli/dkit.py create -p freeform_design -m "宋代极简山水美学 × 现代独立咖啡馆开业海报，米宣纸质感，竖排书法感副标题"

# 3. 参考图风格复刻（传入参考图路径）
python adapters/cli/dkit.py create -p style_clone -m "2026 跨境电商 AI 选品实战课" --files outputs\preview_xhs_cyber_03.png

# 4. 查询任务状态
python adapters/cli/dkit.py status task_xxxxxxxxxxxx

# 5. 局部修改（保留原设计代码/DNA 上下文生成 v2）
python adapters/cli/dkit.py reply task_xxxxxxxxxxxx -a "把主标题再放大一些，增加右侧留白"

# 6. 原子修图示例（必须通过 --files 传入本地图片）
python adapters/cli/dkit.py create -p img_cutout_whitebg -m "商品抠图并生成纯白底图" --files D:\photos\cup.jpg
python adapters/cli/dkit.py create -p img_smart_crop -m "裁剪为 1:1 方图" --files D:\photos\poster.png
python adapters/cli/dkit.py create -p img_remove_watermark -m "去除右下角水印" --files D:\photos\raw.png

# 7. 多页干货套图与文档一键转可编辑 PPTX
python adapters/cli/dkit.py create -p social_carousel_suite -m "制作一套 4 页的『AI 时代职场人必备 3 个自动化思维』小红书干货套图"
python adapters/cli/dkit.py create -p office_doc_to_ppt -m "请根据这份年终总结文档提炼 4 页商业汇报 PPT" --files D:\docs\report.docx

# 8. 多角色专家团（调研分析 -> 策略文案 -> 批量套图与分析报告打包）
python adapters/cli/dkit.py create -p team_brand_marketing_kit -m "为 0 糖低卡东方草本气泡水策划新品上市营销方案并生成 4 页推广套图"
python adapters/cli/dkit.py create -p team_ecom_competitor_suite -m "分析这款保温杯竞品视觉短板并生成差异化 4 页爆款套图" --files D:\photos\competitor.png

# 9. 视频创作（提示词导演包 vs API 直出 MP4 vs 智能配乐混音 vs 旁白三轨混音）
python adapters/cli/dkit.py create -p video_prompt_director -m "为东方草本气泡水策划 15 秒高端商业广告片，3 个镜头，适配 Veo 和可灵"
python adapters/cli/dkit.py create -p video_product_ad -m "一瓶冰镇东方草本气泡水在阳光木桌上缓慢旋转特写，水珠滑落" --files D:\photos\bottle.png
python adapters/cli/dkit.py create -p video_bgm_mix -m "为这条氛围灯广告配一段温暖极简的钢琴氛围 BGM，保留原片触控音效" --files outputs\demo.mp4
python adapters/cli/dkit.py create -p video_voiceover_dub -m "配一段治愈女声旁白：『一盏微光，照亮归家的温柔时刻。』，叠入轻柔 BGM" --files outputs\demo.mp4
python adapters/cli/dkit.py create -p video_auto_subtitle -m "用电商带货粗体字幕烧录金句：『熬夜肌救星，一瓶唤醒透亮好气色』" --files outputs\demo.mp4

# 10. 一稿多端尺寸裂变 & CSV/Excel 表格批量生图
python adapters/cli/dkit.py repurpose task_xxxxxxxxxxxx -f wechat_16_9 -f moments_1_1
python adapters/cli/dkit.py create -p batch_data_design -m "暖白刊物电商商品图系列" --files D:\data\products.csv

# 11. 下载成品到指定目录（支持 .png/.zip/.pptx/.pdf/.mp4/.md）
python adapters/cli/dkit.py download task_xxxxxxxxxxxx -o D:\outputs\final_video.mp4
```
