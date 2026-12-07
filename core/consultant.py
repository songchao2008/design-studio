"""Intelligent Design Brief Consultant (intent diagnosis, 2-turn A/B/C guidance & prompt translation)."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any

from openai import APIConnectionError, APITimeoutError, AsyncOpenAI

from core.brand_kit import format_brand_kit_prompt
from core.config import settings
from core.orchestrator import PresetRegistry
from providers.llm_provider import clean_json_text

_MAX_SESSIONS = 300
_CONSULT_SESSIONS: OrderedDict[str, dict[str, Any]] = OrderedDict()

_DELEGATION_KEYWORDS = (
    "随便",
    "你帮我定",
    "你定",
    "你决定",
    "你看着办",
    "直接出",
    "直接生成",
    "按你觉得最好",
    "都行",
    "听你的",
    "不用问了",
    "默认就行",
)


def _get_or_create_session(session_id: str) -> dict[str, Any]:
    sid = (session_id or "").strip()
    if sid and sid in _CONSULT_SESSIONS:
        _CONSULT_SESSIONS.move_to_end(sid)
        return _CONSULT_SESSIONS[sid]

    if not sid:
        sid = f"consult_{uuid.uuid4().hex[:10]}"

    session: dict[str, Any] = {
        "session_id": sid,
        "turn": 0,
        "history": [],
        "files": [],
    }
    _CONSULT_SESSIONS[sid] = session
    while len(_CONSULT_SESSIONS) > _MAX_SESSIONS:
        _CONSULT_SESSIONS.popitem(last=False)
    return session


def _is_delegation_message(text: str) -> bool:
    cleaned = (text or "").strip()
    return any(kw in cleaned for kw in _DELEGATION_KEYWORDS)


def _is_expert_complete_brief(text: str, has_files: bool = False) -> bool:
    """Detect if the user's single message already specifies scene/size, style/palette, and concrete copy."""
    msg = (text or "").strip()
    if len(msg) < 28:
        return False

    has_size_or_scene = bool(
        re.search(
            r"(\d{3,4}\s*[x×*]\s*\d{3,4}|16:9|9:16|3:4|4:3|1:1|小红书|海报|主图|详情图|PPT|幻灯片|套图|视频|封面)",
            msg,
            re.IGNORECASE,
        )
    )
    has_style_or_color = bool(
        re.search(
            r"(极简|瑞士|网格|杂志|赛博|暗黑|黑金|莫兰迪|复古|国风|宋代|水墨|克莱因蓝|米白|暖白|青瓷|撞色|#[0-9a-fA-F]{6}|配色|风格)",
            msg,
            re.IGNORECASE,
        )
    )
    has_copy_detail = bool(
        re.search(
            r"(主标题|副标题|标题|文案|写上|Slogan|包含|第一页|第1页|“[^”]{3,}”|『[^』]{3,}』|\"[^\"]{3,}\")",
            msg,
            re.IGNORECASE,
        )
    )
    return (has_size_or_scene and has_style_or_color and has_copy_detail) or (
        len(msg) >= 65 and has_style_or_color and (has_size_or_scene or has_files)
    )


def _infer_preset_heuristic(all_text: str, files: list[str], valid_ids: set[str]) -> str:
    """Deterministic fallback preset selector guaranteed to return a valid preset ID."""
    txt = (all_text or "").lower()
    file_exts = {Path(f).suffix.lower() for f in (files or []) if f}

    if ".mp4" in file_exts or ".mov" in file_exts:
        if any(k in txt for k in ("字幕", "烧录")) and "配音" not in txt and "旁白" not in txt:
            if "video_auto_subtitle" in valid_ids:
                return "video_auto_subtitle"
        if any(k in txt for k in ("配音", "旁白", "口播", "女声", "男声")):
            if "video_voiceover_dub" in valid_ids:
                return "video_voiceover_dub"
        if "video_bgm_mix" in valid_ids:
            return "video_bgm_mix"

    if any(ext in file_exts for ext in (".docx", ".pdf", ".pptx", ".md", ".txt")) or (
        "文档" in txt and "ppt" in txt
    ):
        if "office_doc_to_ppt" in valid_ids:
            return "office_doc_to_ppt"

    if any(k in txt for k in ("照着这张", "同款风格", "复刻风格", "参考图")) and file_exts & {
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
    }:
        if "style_clone" in valid_ids:
            return "style_clone"

    if any(k in txt for k in ("抠图", "白底图")):
        if "img_cutout_whitebg" in valid_ids:
            return "img_cutout_whitebg"
    if any(k in txt for k in ("去水印", "消除水印")):
        if "img_remove_watermark" in valid_ids:
            return "img_remove_watermark"
    if any(k in txt for k in ("裁剪", "裁切")):
        if "img_smart_crop" in valid_ids:
            return "img_smart_crop"

    if any(k in txt for k in ("视频", "短片", "广告片", "运镜", "分镜")):
        if any(k in txt for k in ("提示词", "分镜脚本", "veo", "可灵", "runway")):
            if "video_prompt_director" in valid_ids:
                return "video_prompt_director"
        if "video_product_ad" in valid_ids:
            return "video_product_ad"

    if any(k in txt for k in ("竞品分析", "拆解竞品")):
        if "team_ecom_competitor_suite" in valid_ids:
            return "team_ecom_competitor_suite"
    if any(k in txt for k in ("品牌全案", "营销方案", "品牌策略")):
        if "team_brand_marketing_kit" in valid_ids:
            return "team_brand_marketing_kit"

    if any(k in txt for k in ("套图", "多页", "系列卡", "4页", "5页", "6页", "小红书套图", "图文合集")) or "1b" in txt:
        if "social_carousel_suite" in valid_ids:
            return "social_carousel_suite"

    if "ppt" in txt or "幻灯片" in txt or "汇报" in txt:
        if "office_ppt_beautify" in valid_ids:
            return "office_ppt_beautify"

    if any(k in txt for k in ("电商主图", "商品主图", "首图")):
        if "ecom_product_hero" in valid_ids:
            return "ecom_product_hero"
    if any(k in txt for k in ("详情页", "卖点图", "参数图")):
        if "ecom_selling_points" in valid_ids:
            return "ecom_selling_points"

    if any(k in txt for k in ("瑞士", "网格", "克莱因蓝", "非对称", "先锋", "艺术海报", "宋代", "定制海报")):
        if "freeform_design" in valid_ids:
            return "freeform_design"

    if any(k in txt for k in ("大促", "促销海报", "活动海报", "竖版海报", "海报")):
        if "freeform_design" in valid_ids and any(k in txt for k in ("高级", "暖调", "极简", "杂志", "质感")):
            return "freeform_design"
        if "marketing_promo_poster" in valid_ids:
            return "marketing_promo_poster"

    if any(k in txt for k in ("小红书", "封面", "1a")):
        if "freeform_design" in valid_ids:
            return "freeform_design"
        if "social_xhs_cover" in valid_ids:
            return "social_xhs_cover"

    return "freeform_design" if "freeform_design" in valid_ids else next(iter(valid_ids), "social_xhs_cover")


def _build_default_clarification(user_message: str) -> dict[str, Any]:
    topic = (user_message or "您的设计作品").strip()[:28]
    reply = (
        f"收到！为了帮您把「{topic}」做出高质感的商业视觉效果，请直接回复选项编号（例如回复 **1A 2A** 并附上主标题文字）：\n\n"
        "1. **您打算发布在哪个场景 / 画幅？**\n"
        "   - **A.** 单张小红书竖版封面 / 种草海报（900×1200）\n"
        "   - **B.** 小红书多页干货套图（4 页系列图集，900×1200）\n"
        "   - **C.** 朋友圈 / 商业活动长海报（1080×1600）或电商主图（1200×1200）\n"
        "2. **您偏好的视觉气质与色彩情绪是？**\n"
        "   - **A.** 暖调奶油极简杂志风（米白底 `#F6F1E8` + 烘焙焦糖棕 `#A45A32`，温柔诱人）\n"
        "   - **B.** 清新森林轻负担风（鼠尾草绿 `#EDF3EE` + 深林绿 `#1E4631`，突出低糖健康）\n"
        "   - **C.** 高冲击商业促销风（高对比大字报 + 醒目利益标签，突出转化抢购）\n"
        "3. **画面上最核心的一句主标题 / 必现卖点是什么？是否有现成产品实拍图？**\n"
        "   - （可直接写一句话卖点；若暂无图片，我会自动为您绘制高级矢量图形与光影版式）"
    )
    return {
        "status": "need_clarification",
        "reply_message": reply,
        "recommended_preset": "freeform_design",
        "refined_prompt": "",
        "missing_slots": ["使用场景与画幅", "视觉气质与色彩情绪", "核心文案与卖点"],
    }


def _build_synthesized_ready_brief(
    history: list[dict[str, str]],
    files: list[str],
    preset_id: str,
) -> dict[str, Any]:
    user_texts = [h["content"] for h in history if h.get("role") == "user"]
    combined = "；".join(user_texts)

    canvas_spec = "900×1200 竖版（小红书 3:4 黄金比例，四周安全留白 ≥ 56px）"
    if "1080" in combined and "1600" in combined:
        canvas_spec = "1080×1600 商业竖版海报（四周安全留白 ≥ 60px）"
    elif "1920" in combined or "16:9" in combined or "ppt" in combined.lower():
        canvas_spec = "1920×1080 16:9 宽屏画布"
    elif "1:1" in combined or "方图" in combined or "主图" in combined:
        canvas_spec = "1200×1200 1:1 商业方图"

    palette_spec = "暖白奶油纸感底色（#F6F1E8 → #EDE4D5）、深焙摩卡主字色（#241C17）、焦糖暖棕强调色（#B85D32）与 1px 精致分割线（#D8CEC0）"
    if any(k in combined for k in ("克莱因蓝", "瑞士", "网格")):
        palette_spec = "瑞士国际主义米白底色（#F5F3EE）、克莱因蓝核心主色（#002FA7）、深炭黑正文（#141414）与 1px 工业网格线"
    elif any(k in combined for k in ("2b", "2B", "绿", "草本", "清新")):
        palette_spec = "轻盈草本米白底色（#F3F7F4）、深林翠绿主色（#1B4332）、暖琥珀金点缀色（#D97706）"
    elif any(k in combined for k in ("2c", "2C", "黑金", "暗黑")):
        palette_spec = "高阶曜石黑底色（#111215）、香槟金强调色（#D4AF37）、亮白高对比标题（#F8FAFC）"

    refined = (
        f"【商业视觉设计执行 Brief】\n"
        f"1. 核心主题与诉求：{combined}\n"
        f"2. 目标画幅与版式骨架：{canvas_spec}；采用现代编辑出版物（Editorial Magazine）与瑞士网格构图，拒绝廉价圆角白卡模板。\n"
        f"3. 建议色板（HEX）：{palette_spec}。\n"
        f"4. 字体层级与排版规范：主标题采用高对比大字号（68~88px）形成第一视觉落点，搭配精细眉标刊号、结构化核心卖点标签与底部行动号召栏。\n"
        f"5. 视觉装饰与材质：使用纯 CSS 细腻光影层次与定制内联 SVG 矢量插画/徽记几何图形点缀画面，确保文字与背景高对比度、零溢出裁切。"
    )
    if files:
        refined += f"\n6. 已绑定本地素材文件：{', '.join(Path(f).name for f in files)}。"

    return {
        "status": "ready",
        "reply_message": f"设计方案已为您定稿！推荐选用预设 `{preset_id}`，已将您的想法转化为包含精确画幅、色板 HEX 与排版层级的专业设计 Brief，现在即可启动渲染出图。",
        "recommended_preset": preset_id,
        "refined_prompt": refined,
        "missing_slots": [],
    }


async def consult_brief(
    user_message: str,
    session_id: str = "",
    files: list[str] | None = None,
    presets: list[dict[str, Any]] | None = None,
    brand_kit_id: str = "",
) -> dict[str, Any]:
    """Diagnose user design intent, guide with up to 2 turns of A/B/C choices, and emit a production Brief."""
    cleaned_msg = (user_message or "").strip()
    brand_prompt, _brand_logo = format_brand_kit_prompt(brand_kit_id) if (brand_kit_id or "").strip() else ("", None)
    session = _get_or_create_session(session_id)
    session["turn"] = int(session.get("turn", 0)) + 1
    current_turn = session["turn"]

    if files:
        for f in files:
            if f and f not in session["files"]:
                session["files"].append(f)

    session["history"].append({"role": "user", "content": cleaned_msg})

    preset_list = presets if presets is not None else PresetRegistry().list_presets()
    valid_preset_ids = {str(p["id"]) for p in preset_list if p.get("id")}
    presets_catalog_lines = [
        f"- `{p['id']}` ({p.get('category', '')} | {p.get('name', '')}): {p.get('description', '')}"
        for p in preset_list
    ]
    presets_catalog_text = "\n".join(presets_catalog_lines)

    all_user_text = "；".join(h["content"] for h in session["history"] if h.get("role") == "user")
    force_ready = (
        current_turn >= 2
        or _is_delegation_message(cleaned_msg)
        or _is_expert_complete_brief(cleaned_msg, has_files=bool(session["files"]))
    )

    if not settings.llm_api_key:
        chosen_preset = _infer_preset_heuristic(all_user_text, session["files"], valid_preset_ids)
        if force_ready:
            res = _build_synthesized_ready_brief(session["history"], session["files"], chosen_preset)
        else:
            res = _build_default_clarification(cleaned_msg)
            res["recommended_preset"] = chosen_preset
        session["history"].append({"role": "assistant", "content": res["reply_message"]})
        if res["status"] == "ready" and brand_prompt:
            res["refined_prompt"] = f"{res['refined_prompt']}\n\n{brand_prompt}"
        return {
            "session_id": session["session_id"],
            "status": res["status"],
            "turn": current_turn,
            "reply_message": res["reply_message"],
            "recommended_preset": res["recommended_preset"],
            "refined_prompt": res["refined_prompt"],
            "missing_slots": res["missing_slots"],
            "brand_kit_id": (brand_kit_id or "").strip(),
        }

    system_prompt = (
        "你是 Design Studio Engine 的首席商业设计顾问（Design Brief Consultant）。\n"
        "你的职责是：在真正启动渲染前，诊断用户的视觉设计需求是否具备 4 个核心槽位：\n"
        "1) 使用场景与画幅（如小红书封面 900×1200、多页干货套图、商业海报 1080×1600、电商主图、PPT、短视频等）；\n"
        "2) 核心文案与卖点（主标题、关键利益点、优惠或金句）；\n"
        "3) 视觉气质与色彩情绪（如暖白极简杂志风、瑞士国际网格、暗黑科技、清新草本、大字报促销等）；\n"
        "4) 有无现成素材文件（商品图/参考图/文档/视频）。\n\n"
        "【当前系统全部 20 套可用预设列表（recommended_preset 必须严格从中选择）】\n"
        f"{presets_catalog_text}\n\n"
        "【预设匹配重要经验】\n"
        "- 单张独特高审美海报/小红书封面/瑞士网格/定制艺术排版 → 优先选 `freeform_design` 或 `social_xhs_cover` / `marketing_promo_poster`；\n"
        "- 多页小红书/公众号系列套图（4~6 页） → 选 `social_carousel_suite`；\n"
        "- 文档转可编辑 PPT → 选 `office_doc_to_ppt`；单页汇报 PPT → 选 `office_ppt_beautify`；\n"
        "- 需要先做竞品拆解或品牌策略再出 4 页套图 + `.md` 报告 → 选 `team_ecom_competitor_suite` 或 `team_brand_marketing_kit`；\n"
        "- 参考图复刻同款风格 → 选 `style_clone`；抠图/裁剪/去水印 → 选 `img_*`；视频分镜/直出/配乐/配音/字幕 → 选 `video_*`。\n\n"
        "【智能分流硬性铁律】\n"
        f"- 当前对话轮次 turn = {current_turn}，系统判定 force_ready = {force_ready}。\n"
        "- 如果 `force_ready = True`（或用户首次输入已包含明确的主题、尺寸/场景、风格配色与主副标题文案；或用户表达了“随便/你帮我定/直接出”；或已到达第 2 轮 turn >= 2）：\n"
        "  **必须立即返回 `\"status\": \"ready\"`**！绝对禁止继续追问！对于用户未明确提到的槽位（如没有图片、未定具体色值），请你直接按行业最高审美标准自动补全色板 HEX、版式结构与精炼文案。\n"
        "- 仅当 `force_ready = False`（即第 1 轮且用户需求非常模糊简短，如“帮我做张图宣传低糖曲奇”）时：\n"
        "  返回 `\"status\": \"need_clarification\"`，并在 `reply_message` 中给出 **2~3 个简短亲切、带 A / B / C 具体选项的选择题**（例如：1. 场景画幅 A/B/C；2. 视觉风格与色调 A/B/C；3. 核心主标题文案确认），让小白用户只需回复“1A 2B”即可轻松完成。\n\n"
        + (f"\n{brand_prompt}\n" if brand_prompt else "")
        + "【输出格式要求】\n"
        "严格只输出一个合法 JSON 对象（禁止 Markdown 代码块或任何多余解释）：\n"
        "{\n"
        '  "status": "need_clarification" 或 "ready",\n'
        '  "reply_message": "给用户看的自然语言回复（need_clarification 时必须包含清晰的 A. / B. / C. 选项；ready 时为精炼的设计定稿方案确认）",\n'
        '  "recommended_preset": "严格来自上述 20 套预设列表的 preset_id",\n'
        '  "refined_prompt": "当 status=ready 时，输出可直接传给 create_design_task 的详尽专业设计 Brief（必须包含：目标画幅尺寸、版式构图原型、具体色板 HEX 色值、字体层级、核心主副标题/卖点文案、内联 SVG/光影装饰细节及安全留白要求）；当 status=need_clarification 时填空字符串",\n'
        '  "missing_slots": ["若 need_clarification 列出缺失槽位，若 ready 则为 []"]\n'
        "}"
    )

    history_lines = [
        f"{'用户' if item['role'] == 'user' else '顾问'}: {item['content']}"
        for item in session["history"]
    ]
    files_note = (
        f"\n已附带本地文件：{', '.join(session['files'])}"
        if session["files"]
        else "\n已附带本地文件：无（如无需外部实拍图，请在 Brief 中指明采用纯 CSS + 内联 SVG 矢量图形与高级排版实现）"
    )
    user_prompt = (
        f"对话历史（当前第 {current_turn} 轮，force_ready={force_ready}）：\n"
        + "\n".join(history_lines)
        + files_note
        + "\n\n请严格按 JSON Schema 输出诊断或翻译结果。"
    )

    client = AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=45.0,
        max_retries=1,
    )

    parsed: dict[str, Any] | None = None
    try:
        response = await asyncio.wait_for(
            client.chat.completions.create(
                model=settings.llm_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.35,
                max_tokens=2048,
            ),
            timeout=50.0,
        )
        raw = response.choices[0].message.content or "{}"
        cleaned = clean_json_text(raw)
        candidate = json.loads(cleaned)
        if isinstance(candidate, dict):
            parsed = candidate
    except (APIConnectionError, APITimeoutError, asyncio.TimeoutError, json.JSONDecodeError, Exception):
        parsed = None

    fallback_preset = _infer_preset_heuristic(all_user_text, session["files"], valid_preset_ids)

    if not parsed:
        if force_ready:
            parsed = _build_synthesized_ready_brief(session["history"], session["files"], fallback_preset)
        else:
            parsed = _build_default_clarification(cleaned_msg)
            parsed["recommended_preset"] = fallback_preset

    status = str(parsed.get("status") or "").strip().lower()
    if force_ready:
        status = "ready"
    elif status not in {"need_clarification", "ready"}:
        status = "need_clarification"

    rec_preset = str(parsed.get("recommended_preset") or "").strip()
    if rec_preset not in valid_preset_ids:
        rec_preset = fallback_preset

    reply_message = str(parsed.get("reply_message") or "").strip()
    refined_prompt = str(parsed.get("refined_prompt") or "").strip()
    missing_slots = parsed.get("missing_slots")
    if not isinstance(missing_slots, list):
        missing_slots = []

    if status == "need_clarification":
        # Guarantee A/B/C options exist in reply_message
        if not ("A" in reply_message and "B" in reply_message):
            default_clar = _build_default_clarification(cleaned_msg)
            reply_message = default_clar["reply_message"]
            missing_slots = default_clar["missing_slots"]
        refined_prompt = ""
    else:
        missing_slots = []
        if len(refined_prompt) < 30:
            synth = _build_synthesized_ready_brief(session["history"], session["files"], rec_preset)
            refined_prompt = synth["refined_prompt"]
            if not reply_message:
                reply_message = synth["reply_message"]

    session["history"].append({"role": "assistant", "content": reply_message})

    if status == "ready" and brand_prompt:
        refined_prompt = f"{refined_prompt}\n\n{brand_prompt}"

    return {
        "session_id": session["session_id"],
        "status": status,
        "turn": current_turn,
        "reply_message": reply_message,
        "recommended_preset": rec_preset,
        "refined_prompt": refined_prompt,
        "missing_slots": missing_slots,
        "brand_kit_id": (brand_kit_id or "").strip(),
    }
