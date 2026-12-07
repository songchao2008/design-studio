"""Slim LLM provider facade: OpenAI client retries, JSON/HTML cleanup, and prompt delegation."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from openai import APIConnectionError, AsyncOpenAI

from core.config import settings
from providers.llm_mock_data import (
    build_mock_batch_master_template,
    build_mock_freeform_html,
    build_mock_freeform_page_html,
    build_mock_freeform_series_plan,
    build_mock_initial_design,
    build_mock_media_plan,
    build_mock_revision_design,
    build_mock_role_text,
    deep_merge,
    detect_theme_override as _detect_theme_override,
    extract_quoted_or_clause as _extract_quoted_or_clause,
)
from providers.prompts import (
    ECHARTS_FREEFORM_RULES as _ECHARTS_FREEFORM_RULES,
    IMAGE_SLOTS_PROTOCOL as _IMAGE_SLOTS_PROTOCOL,
    SURGICAL_PATCH_PROTOCOL as _SURGICAL_PATCH_PROTOCOL,
    build_batch_master_messages,
    build_carousel_plan_messages,
    build_freeform_html_messages,
    build_freeform_page_html_messages,
    build_plan_freeform_media_messages,
    build_ppt_series_plan_messages,
    format_media_assets_prompt as _format_media_assets_prompt,
    get_ppt_deck_iron_rules,
    is_full_rewrite_request as _is_full_rewrite_request,
)

logger = logging.getLogger(__name__)


def clean_json_text(raw: str) -> str:
    """Strip reasoning <think> blocks, markdown code fences, and isolate the outermost JSON object."""
    text = (raw or "").strip()
    text = re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE).strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        text = text[first_brace : last_brace + 1]
    return text.strip()


def clean_html_text(raw: str) -> str:
    """Strip <think> blocks and extract clean standalone HTML document."""
    text = (raw or "").strip()
    text = re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE).strip()

    fence_match = re.search(r"```(?:html)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    lower = text.lower()
    start_idx = lower.find("<!doctype html")
    if start_idx == -1:
        start_idx = lower.find("<html")
    end_idx = lower.rfind("</html>")
    if start_idx != -1:
        if end_idx != -1 and end_idx > start_idx:
            text = text[start_idx : end_idx + len("</html>")]
        else:
            text = text[start_idx:]
    return text.strip()


def apply_html_patches(current_html: str, patches: list[dict[str, Any]]) -> tuple[str, int, int]:
    """Apply surgical {old, new} snippet replacements to current_html without touching unrelated lines."""
    html = (current_html or "").replace("\r\n", "\n")
    applied_count = 0
    failed_count = 0

    for item in patches or []:
        if not isinstance(item, dict):
            failed_count += 1
            continue
        old_raw = str(item.get("old") or "").replace("\r\n", "\n")
        new_raw = str(item.get("new") or "").replace("\r\n", "\n")
        if not old_raw.strip():
            failed_count += 1
            continue

        if old_raw in html:
            html = html.replace(old_raw, new_raw, 1)
            applied_count += 1
            continue

        old_stripped = old_raw.strip()
        if old_stripped in html:
            html = html.replace(old_stripped, new_raw.strip(), 1)
            applied_count += 1
            continue

        old_lines = [ln.strip() for ln in old_stripped.splitlines() if ln.strip()]
        if old_lines:
            pattern = r"\s*".join(re.escape(ln) for ln in old_lines)
            match = re.search(pattern, html)
            if match:
                html = html[: match.start()] + new_raw.strip() + html[match.end() :]
                applied_count += 1
                continue

        failed_count += 1

    return html, applied_count, failed_count


def _try_resolve_surgical_html_response(raw_response: str, current_html: str) -> str | None:
    """Parse LLM response as a surgical patch JSON, or fall back to full HTML extraction if valid."""
    cleaned_json = clean_json_text(raw_response)
    if cleaned_json.startswith("{") and cleaned_json.endswith("}"):
        try:
            parsed = json.loads(cleaned_json)
            if isinstance(parsed, dict):
                mode = str(parsed.get("mode") or "patch").strip().lower()
                if mode == "patch" and isinstance(parsed.get("patches"), list):
                    patched_html, applied, failed = apply_html_patches(current_html, parsed["patches"])
                    msg = f"Surgical patch applied={applied}, failed={failed}"
                    logger.info(msg)
                    print(f"[SurgicalPatch] {msg}", flush=True)
                    if applied > 0 and "<html" in patched_html.lower() and "</html>" in patched_html.lower():
                        return patched_html
                elif mode == "rewrite" and isinstance(parsed.get("html"), str):
                    rewritten = clean_html_text(parsed["html"])
                    if "<html" in rewritten.lower() and "</html>" in rewritten.lower():
                        return rewritten
        except json.JSONDecodeError:
            pass

    html_code = clean_html_text(raw_response)
    if "<html" in html_code.lower() and "</html>" in html_code.lower():
        return html_code
    return None


async def _chat_completion(
    messages: list[dict[str, str]],
    temperature: float = 0.5,
    max_tokens: int = 8192,
    timeout: float = 120.0,
    client_retries: int = 1,
    conn_attempts: int = 2,
    conn_backoff: float = 3.0,
    hard_timeout: float | None = None,
) -> str:
    """Run an OpenAI chat completion with transient-connection retry and optional hard wait_for."""
    client = AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=timeout,
        max_retries=client_retries,
    )
    response = None
    for conn_try in range(conn_attempts):
        try:
            coro = client.chat.completions.create(
                model=settings.llm_model,
                messages=messages,  # type: ignore[arg-type]
                temperature=temperature,
                max_tokens=max_tokens,
            )
            response = await asyncio.wait_for(coro, timeout=hard_timeout) if hard_timeout else await coro
            break
        except (APIConnectionError, asyncio.TimeoutError):
            if conn_try == conn_attempts - 1:
                raise
            await asyncio.sleep(conn_backoff)
    return (response.choices[0].message.content or "") if response else ""


async def generate_design_json(
    preset: dict[str, Any],
    instruction: str,
    current_design: dict[str, Any] | None = None,
    history: list[dict[str, Any]] | None = None,
    is_revision: bool = False,
) -> dict[str, Any]:
    """Generate or revise structured Design JSON via OpenAI-compatible LLM or mock fallback."""
    if not settings.llm_api_key:
        if is_revision and current_design:
            return build_mock_revision_design(preset, instruction, current_design)
        return build_mock_initial_design(preset, instruction)

    system_prompt = preset.get("system_prompt", "请输出合法的 JSON 对象。")
    if is_revision and current_design:
        user_content = (
            "这是一次【局部微调】请求。请基于当前生效的 Design JSON，仅按用户新指令修改需要调整的字段，"
            "其余未提及字段尽量保持一致，输出完整的更新后纯 JSON：\n\n"
            f"当前 Design JSON：\n{json.dumps(current_design, ensure_ascii=False, indent=2)}\n\n"
            f"用户修改指令：{instruction}"
        )
    else:
        history_snippet = ""
        if history:
            recent = [f"{item.get('role', 'user')}: {item.get('content', '')}" for item in history[-6:]]
            history_snippet = "\n历史上下文：\n" + "\n".join(recent)
        user_content = f"用户设计需求：{instruction}{history_snippet}\n请严格按 Schema 输出纯 JSON。"

    messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_content}]
    for attempt in range(2):
        last_raw = await _chat_completion(
            messages=messages,
            temperature=0.4,
            max_tokens=8192,
            timeout=120.0,
            client_retries=4,
            conn_attempts=2,
            conn_backoff=5.0,
        )
        try:
            parsed = json.loads(clean_json_text(last_raw))
            if isinstance(parsed, dict):
                return parsed
            raise ValueError("LLM did not return a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            if attempt == 0:
                messages.append({"role": "assistant", "content": last_raw})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"你刚才输出的内容无法被 json.loads 解析（错误：{exc}）。"
                            "请立即修复格式问题，只输出严格合法的单个 JSON 对象，不要包含任何 Markdown 代码块或多余文字。"
                        ),
                    }
                )
            else:
                raise RuntimeError(f"LLM JSON 解析失败（已重试 1 次）：{exc}") from exc

    raise RuntimeError("Unexpected LLM JSON generation termination")


async def plan_freeform_media(
    user_prompt: str,
    canvas: dict[str, Any],
    attached_files: list[str] | None = None,
    brand_prompt: str = "",
) -> dict[str, Any]:
    """Plan optional photography/image_slots for a standalone freeform canvas."""
    if not settings.llm_api_key:
        return build_mock_media_plan(user_prompt, canvas, attached_files)

    messages = build_plan_freeform_media_messages(user_prompt, canvas, attached_files, brand_prompt)
    try:
        raw = await _chat_completion(
            messages=messages,
            temperature=0.3,
            max_tokens=1536,
            timeout=45.0,
            hard_timeout=50.0,
            conn_attempts=1,
        )
        parsed = json.loads(clean_json_text(raw or "{}"))
        if isinstance(parsed, dict):
            raw_slots = parsed.get("image_slots")
            slots = [dict(s) for s in raw_slots[:2] if isinstance(s, dict)] if isinstance(raw_slots, list) else []
            return {"visual_direction": str(parsed.get("visual_direction") or ""), "image_slots": slots}
    except Exception as exc:
        logger.warning("单页媒体槽位规划失败，使用启发式回退：%s", exc)

    return build_mock_media_plan(user_prompt, canvas, attached_files)


async def generate_freeform_html(
    system_prompt: str,
    user_prompt: str,
    canvas: dict[str, Any],
    style_dna: str = "",
    current_html: str = "",
    fix_instructions: str = "",
    attached_files: list[str] | None = None,
    brand_prompt: str = "",
    media_assets: dict[str, str] | None = None,
) -> str:
    """Generate or revise a standalone commercial HTML+CSS+SVG document."""
    if not settings.llm_api_key:
        return build_mock_freeform_html(
            user_prompt=user_prompt,
            canvas=canvas,
            style_dna=style_dna,
            current_html=current_html,
            fix_instructions=fix_instructions,
            media_assets=media_assets,
        )

    messages = build_freeform_html_messages(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        canvas=canvas,
        style_dna=style_dna,
        current_html=current_html,
        fix_instructions=fix_instructions,
        attached_files=attached_files,
        brand_prompt=brand_prompt,
        media_assets=media_assets,
    )

    for attempt in range(2):
        last_raw = await _chat_completion(
            messages=messages,
            temperature=0.5,
            max_tokens=16384,
            timeout=120.0,
            client_retries=4,
            conn_attempts=3,
            conn_backoff=5.0,
        )
        if current_html and fix_instructions:
            resolved_html = _try_resolve_surgical_html_response(last_raw, current_html)
            if resolved_html:
                return resolved_html
            if attempt == 0:
                logger.warning("Surgical patch missed or invalid JSON; falling back to full HTML rewrite on retry.")
                messages.append({"role": "assistant", "content": last_raw})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "刚才的补丁未能精确匹配原 HTML。请直接输出修改后的完整单文件 HTML 代码"
                            "（必须以 <!DOCTYPE html> 开头并以 </html> 完整结尾，保持未修改元素原封不动）。"
                        ),
                    }
                )
                continue

        html_code = clean_html_text(last_raw)
        if "<html" in html_code.lower() and "</html>" in html_code.lower():
            return html_code
        if attempt == 0:
            messages.append({"role": "assistant", "content": last_raw})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "你刚才输出的内容不是完整闭合的 HTML 文档（缺少 <html> 或 </html>）。"
                        "请立即重新输出完整的单文件 HTML，必须以 <!DOCTYPE html> 开头并以 </html> 完整结尾，不要附带任何额外解释。"
                    ),
                }
            )

    raise RuntimeError("LLM 未能生成完整的单文件 HTML 文档（已重试 1 次）")


async def generate_role_text(
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 4096,
) -> str:
    """Generate clean Markdown strategy/analysis text for a team role."""
    if not settings.llm_api_key:
        return build_mock_role_text(user_prompt)

    raw = await _chat_completion(
        messages=[{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
        temperature=0.5,
        max_tokens=max_tokens,
        timeout=120.0,
        client_retries=4,
        conn_attempts=3,
        conn_backoff=5.0,
    )
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE).strip()
    return cleaned or "已完成阶段分析与策略梳理。"


async def generate_freeform_series_plan(
    system_prompt: str,
    user_prompt: str,
    canvas: dict[str, Any],
    current_plan: dict[str, Any] | None = None,
    feedback: str = "",
    deck_mode: bool = False,
    brand_prompt: str = "",
    attached_files: list[str] | None = None,
) -> dict[str, Any]:
    """Plan unified visual DNA (series_dna) and non-repetitive per-page layout archetypes."""
    if not settings.llm_api_key:
        return build_mock_freeform_series_plan(user_prompt, canvas, deck_mode=deck_mode)

    builder = build_ppt_series_plan_messages if deck_mode else build_carousel_plan_messages
    messages = builder(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        canvas=canvas,
        current_plan=current_plan,
        feedback=feedback,
        brand_prompt=brand_prompt,
        attached_files=attached_files,
    )
    for attempt in range(2):
        last_raw = await _chat_completion(
            messages=messages,
            temperature=0.45,
            max_tokens=8192,
            timeout=60.0,
            client_retries=1,
            conn_attempts=2,
            conn_backoff=3.0,
            hard_timeout=65.0,
        )
        try:
            parsed = json.loads(clean_json_text(last_raw))
            if isinstance(parsed, dict) and isinstance(parsed.get("pages"), list) and parsed["pages"]:
                return parsed
            raise ValueError("JSON 缺少有效的 pages 列表")
        except (json.JSONDecodeError, ValueError) as exc:
            if attempt == 0:
                messages.append({"role": "assistant", "content": last_raw})
                messages.append(
                    {
                        "role": "user",
                        "content": f"JSON 格式校验失败（{exc}）。请只输出严格合法的单个 JSON 对象，包含 series_dna 与非空 pages 列表。",
                    }
                )
            else:
                raise RuntimeError(f"多页自由策划 JSON 解析失败：{exc}") from exc

    raise RuntimeError("Unexpected freeform series plan termination")


async def generate_freeform_page_html(
    series_dna: str | dict[str, Any],
    page_spec: dict[str, Any],
    total_pages: int,
    canvas: dict[str, Any],
    current_html: str = "",
    fix_instructions: str = "",
    attached_files: list[str] | None = None,
    deck_mode: bool = False,
    brand_prompt: str = "",
    media_assets: dict[str, str] | None = None,
) -> str:
    """Generate or revise a bespoke standalone HTML+CSS+SVG page adhering to series_dna."""
    if not settings.llm_api_key:
        return build_mock_freeform_page_html(
            page_spec=page_spec,
            total_pages=total_pages,
            canvas=canvas,
            current_html=current_html,
            fix_instructions=fix_instructions,
            media_assets=media_assets,
        )

    page_no = int(page_spec.get("page_no", 1))
    messages = build_freeform_page_html_messages(
        series_dna=series_dna,
        page_spec=page_spec,
        total_pages=total_pages,
        canvas=canvas,
        extra_deck_rules=get_ppt_deck_iron_rules() if deck_mode else "",
        current_html=current_html,
        fix_instructions=fix_instructions,
        attached_files=attached_files,
        brand_prompt=brand_prompt,
        media_assets=media_assets,
    )

    for attempt in range(2):
        last_raw = await _chat_completion(
            messages=messages,
            temperature=0.5,
            max_tokens=8192,
            timeout=95.0,
            client_retries=1,
            conn_attempts=2,
            conn_backoff=3.0,
            hard_timeout=95.0,
        )
        if current_html and fix_instructions:
            resolved_html = _try_resolve_surgical_html_response(last_raw, current_html)
            if resolved_html:
                return resolved_html
            if attempt == 0:
                logger.warning("Page surgical patch missed; falling back to full HTML rewrite on retry.")
                messages.append({"role": "assistant", "content": last_raw})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "刚才的补丁未能匹配原 HTML。请直接输出以 <!DOCTYPE html> 开头并以 </html> 结尾的完整单文件 HTML，"
                            "务必保持未修改的 SVG 与页脚代码原封不动。"
                        ),
                    }
                )
                continue

        html_code = clean_html_text(last_raw)
        if "<html" in html_code.lower() and "</html>" in html_code.lower():
            return html_code
        if attempt == 0:
            messages.append({"role": "assistant", "content": last_raw})
            messages.append(
                {
                    "role": "user",
                    "content": "刚才输出的 HTML 未完整闭合（缺少 <html> 或 </html>）。请立即输出以 <!DOCTYPE html> 开头并以 </html> 结尾的完整单文件 HTML。",
                }
            )

    raise RuntimeError(f"第 {page_no} 页自由 HTML 生成失败（未闭合）")


async def generate_batch_master_template(
    system_prompt: str,
    user_prompt: str,
    canvas: dict[str, Any],
    text_columns: list[str],
    sample_row: dict[str, str],
    has_row_image: bool,
    brand_prompt: str = "",
) -> dict[str, Any]:
    """Generate a unified series_dna and placeholder-driven HTML master template from row 1."""
    if not settings.llm_api_key:
        return build_mock_batch_master_template(user_prompt, canvas, text_columns, has_row_image)

    messages = build_batch_master_messages(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        canvas=canvas,
        text_columns=text_columns,
        sample_row=sample_row,
        has_row_image=has_row_image,
        brand_prompt=brand_prompt,
    )
    for attempt in range(2):
        last_raw = await _chat_completion(
            messages=messages,
            temperature=0.45,
            max_tokens=12288,
            timeout=95.0,
            client_retries=2,
            conn_attempts=2,
            conn_backoff=3.0,
            hard_timeout=95.0,
        )
        try:
            parsed = json.loads(clean_json_text(last_raw))
            master_html = clean_html_text(str(parsed.get("master_html") or ""))
            if "<html" in master_html.lower() and "</html>" in master_html.lower():
                return {"series_dna": parsed.get("series_dna") or {}, "master_html": master_html}
            raise ValueError("master_html 未完整闭合")
        except (json.JSONDecodeError, ValueError) as exc:
            if attempt == 0:
                messages.append({"role": "assistant", "content": last_raw})
                messages.append(
                    {
                        "role": "user",
                        "content": f"解析失败（{exc}）。请只输出严格合法的 JSON，含 series_dna 与完整闭合 <!DOCTYPE html>...</html> 的 master_html。",
                    }
                )
            else:
                logger.warning("批量母版 LLM 生成失败，回退确定性母版：%s", exc)
                return build_mock_batch_master_template(user_prompt, canvas, text_columns, has_row_image)

    return build_mock_batch_master_template(user_prompt, canvas, text_columns, has_row_image)


class LLMProvider:
    """Object-oriented facade exposing all LLMProvider generation & planning methods."""

    clean_json_text = staticmethod(clean_json_text)
    clean_html_text = staticmethod(clean_html_text)
    deep_merge = staticmethod(deep_merge)
    apply_html_patches = staticmethod(apply_html_patches)

    async def generate_design_json(
        self,
        preset: dict[str, Any],
        instruction: str,
        current_design: dict[str, Any] | None = None,
        history: list[dict[str, Any]] | None = None,
        is_revision: bool = False,
    ) -> dict[str, Any]:
        return await generate_design_json(preset, instruction, current_design, history, is_revision)

    async def plan_freeform_media(
        self,
        user_prompt: str,
        canvas: dict[str, Any],
        attached_files: list[str] | None = None,
        brand_prompt: str = "",
    ) -> dict[str, Any]:
        return await plan_freeform_media(user_prompt, canvas, attached_files, brand_prompt)

    async def generate_freeform_html(
        self,
        system_prompt: str,
        user_prompt: str,
        canvas: dict[str, Any],
        style_dna: str = "",
        current_html: str = "",
        fix_instructions: str = "",
        attached_files: list[str] | None = None,
        brand_prompt: str = "",
        media_assets: dict[str, str] | None = None,
    ) -> str:
        return await generate_freeform_html(
            system_prompt,
            user_prompt,
            canvas,
            style_dna,
            current_html,
            fix_instructions,
            attached_files,
            brand_prompt,
            media_assets,
        )

    async def generate_role_text(self, system_prompt: str, user_prompt: str, max_tokens: int = 4096) -> str:
        return await generate_role_text(system_prompt, user_prompt, max_tokens)

    async def generate_freeform_series_plan(
        self,
        system_prompt: str,
        user_prompt: str,
        canvas: dict[str, Any],
        current_plan: dict[str, Any] | None = None,
        feedback: str = "",
        deck_mode: bool = False,
        brand_prompt: str = "",
        attached_files: list[str] | None = None,
    ) -> dict[str, Any]:
        return await generate_freeform_series_plan(
            system_prompt,
            user_prompt,
            canvas,
            current_plan,
            feedback,
            deck_mode,
            brand_prompt,
            attached_files,
        )

    async def generate_freeform_page_html(
        self,
        series_dna: str | dict[str, Any],
        page_spec: dict[str, Any],
        total_pages: int,
        canvas: dict[str, Any],
        current_html: str = "",
        fix_instructions: str = "",
        attached_files: list[str] | None = None,
        deck_mode: bool = False,
        brand_prompt: str = "",
        media_assets: dict[str, str] | None = None,
    ) -> str:
        return await generate_freeform_page_html(
            series_dna,
            page_spec,
            total_pages,
            canvas,
            current_html,
            fix_instructions,
            attached_files,
            deck_mode,
            brand_prompt,
            media_assets,
        )

    async def generate_batch_master_template(
        self,
        system_prompt: str,
        user_prompt: str,
        canvas: dict[str, Any],
        text_columns: list[str],
        sample_row: dict[str, str],
        has_row_image: bool,
        brand_prompt: str = "",
    ) -> dict[str, Any]:
        return await generate_batch_master_template(
            system_prompt,
            user_prompt,
            canvas,
            text_columns,
            sample_row,
            has_row_image,
            brand_prompt,
        )
