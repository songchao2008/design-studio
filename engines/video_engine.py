"""Dual-mode + BGM-mixing Video Creation Engine (prompt_pack, api_generate, bgm_mix)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.config import settings
from core.doc_parser import extract_text_from_file, is_document_file
from providers.audio_provider import (
    generate_bgm,
    generate_tts_voiceover,
    mix_bgm_with_video,
    probe_media_info,
)
from providers.image_provider import generate_background_image
from providers.llm_provider import generate_design_json, generate_role_text
from providers.video_provider import generate_video_clip
from renderers.export_renderer import export_images_to_zip
from renderers.subtitle_renderer import (
    build_subtitle_cues,
    burn_subtitles_to_video,
    generate_subtitle_files,
)

_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
_AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".flac"}


def _resolve_local_file(raw_path: str | None) -> Path | None:
    if not raw_path:
        return None
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = (settings.base_dir / candidate).resolve()
    if candidate.exists() and candidate.is_file():
        return candidate
    return None


def _canvas_from_aspect(aspect_ratio: str) -> tuple[int, int]:
    ratio = (aspect_ratio or "16:9").strip()
    mapping = {
        "9:16": (720, 1280),
        "3:4": (900, 1200),
        "1:1": (1024, 1024),
        "4:3": (1200, 900),
        "16:9": (1280, 720),
    }
    return mapping.get(ratio, (1280, 720))


def _parse_keep_original_sfx(instruction: str) -> bool:
    """Keep original SFX by default unless user explicitly asks to drop/replace original audio."""
    text = (instruction or "").strip()
    drop_keywords = ("不要原声", "替换原音轨", "替换原声", "去掉原声", "去除原声", "关闭原声", "静音原声")
    return not any(kw in text for kw in drop_keywords)


def _select_tts_voice(instruction: str) -> str:
    """Choose male or female Qwen TTS voice ID based on user cues."""
    text = (instruction or "").strip()
    if any(k in text for k in ("男声", "男音", "男旁白", "磁性男", "鲁风", "longanlufeng")):
        return "longanlufeng"
    return settings.tts_voice or "longanlingxin"


def _extract_explicit_voiceover_text(instruction: str) -> str:
    """Extract quoted voiceover copy from instruction if user gave exact lines."""
    for pat in (r"『([^』]{4,220})』", r"“([^”]{4,220})”", r'"([^"]{4,220})"'):
        m = re.search(pat, instruction or "")
        if m:
            return m.group(1).strip()
    return ""


def _wants_bgm_in_voiceover(instruction: str, audio_files: list[Path]) -> bool:
    if audio_files:
        return True
    lower = (instruction or "").lower()
    return any(k in lower for k in ("bgm", "配乐", "钢琴", "音乐", "背景音"))


def _wants_subtitles(instruction: str) -> bool:
    text = (instruction or "").strip()
    return not any(k in text for k in ("不要字幕", "无字幕", "关闭字幕", "不加字幕", "去掉字幕"))


def _select_subtitle_style(instruction: str) -> str:
    text = (instruction or "").lower()
    if any(k in text for k in ("电商", "带货", "粗体", "爆款", "醒目", "ecom_impact")):
        return "ecom_impact"
    if any(k in text for k in ("电影", "宽屏", "胶片", "cinema_sub")):
        return "cinema_sub"
    return "minimal_luxury"


def _normalize_bgm_prompt(raw_prompt: str, fallback_context: str = "") -> str:
    """Ensure instrumental-only guidance is present in English commercial BGM prompts."""
    cleaned = re.sub(r"```[a-z]*|```", "", (raw_prompt or "")).strip()
    if not cleaned:
        cleaned = (
            f"Warm minimalist ambient commercial background score inspired by {fallback_context[:80] or 'luxury lifestyle'}, "
            "soft felt piano chords, gentle atmospheric synth pad, subtle organic percussion, smooth dynamic arc, 88 BPM"
        )
    if "instrumental" not in cleaned.lower():
        cleaned = f"{cleaned}, Instrumental only, no vocals"
    elif "no vocals" not in cleaned.lower():
        cleaned = f"{cleaned}, no vocals"
    return cleaned


def _render_prompts_markdown(
    task_id: str,
    version: int,
    preset: dict[str, Any],
    instruction: str,
    storyboard: dict[str, Any],
    keyframe_path: Path | None,
) -> str:
    title = str(storyboard.get("title") or "商业视频创作脚本").strip()
    aspect_ratio = str(storyboard.get("aspect_ratio") or "16:9").strip()
    style_summary = str(storyboard.get("style_summary") or "电影级商业质感，光影层次分明。").strip()
    shots = storyboard.get("shots") or []

    lines: list[str] = [
        f"# {title}（v{version}）",
        "",
        f"- **任务 ID**：`{task_id}`",
        f"- **预设模式**：{preset.get('name', preset.get('id'))}（`{preset.get('video_mode', 'prompt_pack')}`）",
        f"- **建议画幅**：`{aspect_ratio}`",
        f"- **原始需求**：{instruction}",
        f"- **视觉与镜头基调**：{style_summary}",
    ]
    if keyframe_path is not None:
        lines.append(f"- **首帧参考图**：`{keyframe_path.name}`（可直接上传至 Veo / 可灵 / Runway / 海螺 作为图生视频首帧）")

    lines.extend(["", "---", ""])

    for idx, shot in enumerate(shots, start=1):
        shot_no = shot.get("shot_no") or idx
        duration_sec = shot.get("duration_sec") or 5
        camera = str(shot.get("camera_movement") or "缓慢推镜").strip()
        visual = str(shot.get("visual_desc") or "").strip()
        audio = str(shot.get("audio_and_voiceover") or "环境氛围音效 + 轻柔旁白").strip()
        prompt_en = str(shot.get("prompt_en") or "").strip()
        prompt_zh = str(shot.get("prompt_zh") or "").strip()

        lines.extend(
            [
                f"## 镜头 {shot_no}（时长：{duration_sec}s | 运镜：{camera}）",
                "",
                f"- **画面描述**：{visual}",
                f"- **声音 / 旁白**：{audio}",
                "",
                "**英文提示词（适配 Veo / 可灵 / Runway / Hailuo，可直接复制）**：",
                "```text",
                prompt_en or "Cinematic commercial product shot, smooth slow push-in camera movement, natural lighting, 4k photorealistic.",
                "```",
                "",
                "**中文提示词（适配国内视频工具）**：",
                "```text",
                prompt_zh or visual,
                "```",
                "",
                "---",
                "",
            ]
        )

    bgm_style_zh = str(storyboard.get("bgm_style_zh") or "温暖商业氛围纯音乐，温和钢琴与空气感铺底，渐进情绪曲线").strip()
    bgm_bpm = str(storyboard.get("bgm_bpm") or "88").strip()
    bgm_prompt_en = _normalize_bgm_prompt(
        str(storyboard.get("bgm_prompt_en") or ""),
        fallback_context=f"{title} - {style_summary}",
    )

    lines.extend(
        [
            "## BGM 商业配乐提示词（适配 Suno / Udio / 海螺音乐）",
            "",
            f"- **推荐情绪与配器**：{bgm_style_zh}（建议速度：{bgm_bpm} BPM）",
            "",
            "**纯音乐英文提示词（可直接复制）**：",
            "```text",
            bgm_prompt_en,
            "```",
            "",
        ]
    )

    return "\n".join(lines).strip() + "\n"


class VideoWorkflowRunner:
    """Orchestrates storyboard generation, keyframe synthesis, BGM mixing, and MP4 output."""

    def _split_media_files(
        self, active_files: list[str]
    ) -> tuple[list[Path], list[Path], list[Path], list[str]]:
        image_files: list[Path] = []
        video_files: list[Path] = []
        audio_files: list[Path] = []
        doc_snippets: list[str] = []

        for raw_file in active_files:
            candidate = _resolve_local_file(raw_file)
            if candidate is None:
                continue
            suffix = candidate.suffix.lower()
            if suffix in _IMAGE_EXTENSIONS:
                image_files.append(candidate)
            elif suffix in _VIDEO_EXTENSIONS:
                video_files.append(candidate)
            elif suffix in _AUDIO_EXTENSIONS:
                audio_files.append(candidate)
            elif is_document_file(candidate):
                extracted = extract_text_from_file(candidate, max_chars=8000)
                if extracted:
                    doc_snippets.append(f"【参考文档：{candidate.name}】\n{extracted}")

        return image_files, video_files, audio_files, doc_snippets

    async def _run_bgm_mix_mode(
        self,
        task_id: str,
        version: int,
        preset: dict[str, Any],
        instruction: str,
        video_files: list[Path],
        audio_files: list[Path],
    ) -> dict[str, Any]:
        """Add or mix commercial instrumental BGM onto an existing video clip."""
        source_video = video_files[0]
        media_info = probe_media_info(source_video)
        clip_duration = max(3.0, float(media_info.get("duration") or 6.0))
        keep_original_sfx = _parse_keep_original_sfx(instruction)

        bgm_gen_info: dict[str, Any] = {}
        bgm_prompt = ""
        if audio_files:
            bgm_path = audio_files[0]
            bgm_gen_info = {
                "output_path": str(bgm_path),
                "used_mock": False,
                "provider": "user_audio_upload",
                "model": "",
                "fallback_reason": "",
            }
        else:
            bgm_sys = str(
                preset.get("system_prompt")
                or "你是资深商业配乐总监，请将用户的配乐要求转写为一段简洁精确的英文纯音乐生成提示词（包含乐器、氛围、BPM，必须附带 Instrumental only, no vocals）。只输出这一段英文提示词。"
            ).strip()
            raw_music_prompt = await generate_role_text(
                system_prompt=bgm_sys,
                user_prompt=f"视频时长约 {clip_duration:.1f} 秒。用户配乐需求：{instruction}",
                max_tokens=512,
            )
            bgm_prompt = _normalize_bgm_prompt(raw_music_prompt, fallback_context=instruction)
            bgm_target = (settings.outputs_dir / f"{task_id}_v{version}_bgm.mp3").resolve()
            bgm_gen_info = await generate_bgm(
                prompt=bgm_prompt,
                duration_sec=clip_duration,
                output_path=bgm_target,
            )
            bgm_path = Path(bgm_gen_info["output_path"])

        final_mp4 = (settings.outputs_dir / f"{task_id}_v{version}.mp4").resolve()
        mix_bgm_with_video(
            video_path=source_video,
            bgm_path=bgm_path,
            output_path=final_mp4,
            keep_original_sfx=keep_original_sfx,
        )

        sfx_note = "保留原片音效与双轨混音" if (keep_original_sfx and media_info.get("has_audio")) else "已封装全新纯净 BGM 音轨"
        if bgm_gen_info.get("used_mock"):
            critic_report = f"视频智能配乐完成（{sfx_note}；音乐接口降级：{bgm_gen_info.get('fallback_reason', '')}）"
        else:
            critic_report = f"视频智能配乐与商业响度混音完成（{sfx_note}，来源：{bgm_gen_info.get('provider')}）。"

        return {
            "primary_output": str(final_mp4),
            "critic_report": critic_report,
            "design_json": {
                "video_mode": "bgm_mix",
                "source_video": str(source_video),
                "keep_original_sfx": keep_original_sfx,
                "had_original_audio": bool(media_info.get("has_audio")),
                "duration_sec": round(clip_duration, 2),
                "bgm_prompt": bgm_prompt,
                "bgm_file": str(bgm_path),
                "bgm_generation": bgm_gen_info,
                "output_files": {
                    "mp4": str(final_mp4),
                    "bgm": str(bgm_path),
                },
            },
        }

    async def _run_voiceover_mix_mode(
        self,
        task_id: str,
        version: int,
        preset: dict[str, Any],
        instruction: str,
        video_files: list[Path],
        audio_files: list[Path],
    ) -> dict[str, Any]:
        """Synthesize Qwen TTS narration and mix with original SFX + optional BGM into MP4."""
        source_video = video_files[0]
        media_info = probe_media_info(source_video)
        clip_duration = max(3.0, float(media_info.get("duration") or 6.0))
        keep_original_sfx = _parse_keep_original_sfx(instruction)
        chosen_voice = _select_tts_voice(instruction)

        explicit_vo = _extract_explicit_voiceover_text(instruction)
        if explicit_vo:
            vo_text = explicit_vo
        else:
            max_chars = max(14, min(60, int(clip_duration * 3.5)))
            vo_sys = str(
                preset.get("system_prompt")
                or f"你是广告配音编导，请根据需求写出适合 {clip_duration:.0f} 秒短视频的口播旁白文案（不超过 {max_chars} 字）。只输出可直接朗读的纯净中文台词正文，不要包含任何引号、舞台提示或旁白字样。"
            ).strip()
            vo_text = await generate_role_text(
                system_prompt=vo_sys,
                user_prompt=f"视频时长约 {clip_duration:.1f} 秒。配音需求：{instruction}",
                max_tokens=300,
            )
            vo_text = re.sub(r"[#*`\n]+", " ", vo_text).strip().strip("“”\"'『』")

        vo_target = (settings.outputs_dir / f"{task_id}_v{version}_voiceover.mp3").resolve()
        tts_gen_info = await generate_tts_voiceover(
            text=vo_text,
            output_path=vo_target,
            voice=chosen_voice,
        )
        vo_path = Path(tts_gen_info["output_path"])
        vo_info = probe_media_info(vo_path)
        vo_duration = max(1.0, float(vo_info.get("duration") or 3.0))

        bgm_path: Path | None = None
        bgm_gen_info: dict[str, Any] = {}
        if _wants_bgm_in_voiceover(instruction, audio_files):
            if audio_files:
                bgm_path = audio_files[0]
                bgm_gen_info = {
                    "output_path": str(bgm_path),
                    "used_mock": False,
                    "provider": "user_audio_upload",
                    "model": "",
                    "fallback_reason": "",
                }
            else:
                bgm_prompt = _normalize_bgm_prompt("", fallback_context=instruction)
                bgm_target = (settings.outputs_dir / f"{task_id}_v{version}_bgm.mp3").resolve()
                bgm_gen_info = await generate_bgm(
                    prompt=bgm_prompt,
                    duration_sec=clip_duration,
                    output_path=bgm_target,
                )
                bgm_path = Path(bgm_gen_info["output_path"])

        want_subs = _wants_subtitles(instruction)
        sub_style = _select_subtitle_style(instruction)
        final_mp4 = (settings.outputs_dir / f"{task_id}_v{version}.mp4").resolve()
        mix_target = (
            (settings.outputs_dir / f"{task_id}_v{version}_mixed.mp4").resolve()
            if want_subs
            else final_mp4
        )
        mix_bgm_with_video(
            video_path=source_video,
            bgm_path=bgm_path,
            output_path=mix_target,
            keep_original_sfx=keep_original_sfx,
            voiceover_path=vo_path,
            voiceover_delay_sec=0.35,
        )

        ass_path_str = ""
        srt_path_str = ""
        subtitle_cues: list[dict[str, Any]] = []
        if want_subs:
            vid_w = int(media_info.get("width") or 1280)
            vid_h = int(media_info.get("height") or 720)
            max_chars = 14 if vid_h > vid_w else 18
            aligned_dur = min(vo_duration, max(1.0, clip_duration - 0.45))
            subtitle_cues = build_subtitle_cues(
                script=vo_text,
                start_sec=0.35,
                duration_sec=aligned_dur,
                max_chars=max_chars,
            )
            ass_path = (settings.outputs_dir / f"{task_id}_v{version}.ass").resolve()
            srt_path = (settings.outputs_dir / f"{task_id}_v{version}.srt").resolve()
            generate_subtitle_files(
                cues=subtitle_cues,
                width=vid_w,
                height=vid_h,
                style=sub_style,
                output_ass=ass_path,
                output_srt=srt_path,
            )
            burn_subtitles_to_video(video_path=mix_target, ass_path=ass_path, output_path=final_mp4)
            ass_path_str = str(ass_path)
            srt_path_str = str(srt_path)

        tts_note = (
            f"配音降级（{tts_gen_info.get('fallback_reason', '')}）"
            if tts_gen_info.get("used_mock")
            else f"千问 TTS ({tts_gen_info.get('model')} / {chosen_voice}) 合成完成"
        )
        mix_scope = "三轨混音（原声+旁白+BGM）" if bgm_path is not None else "双轨/旁白合成"
        sub_note = f"，已自动烧录 {sub_style} 商业字幕（共 {len(subtitle_cues)} 条）" if want_subs else ""
        critic_report = f"{mix_scope}交付完成：{tts_note}{sub_note}。"

        out_files: dict[str, Any] = {
            "mp4": str(final_mp4),
            "voiceover": str(vo_path),
        }
        if bgm_path is not None:
            out_files["bgm"] = str(bgm_path)
        if want_subs:
            out_files["mixed_mp4"] = str(mix_target)
            out_files["ass"] = ass_path_str
            out_files["srt"] = srt_path_str

        design_payload: dict[str, Any] = {
            "video_mode": "voiceover_mix",
            "source_video": str(source_video),
            "keep_original_sfx": keep_original_sfx,
            "had_original_audio": bool(media_info.get("has_audio")),
            "duration_sec": round(clip_duration, 2),
            "voiceover_duration_sec": round(vo_duration, 3),
            "voiceover_text": vo_text,
            "voiceover_voice": chosen_voice,
            "voiceover_file": str(vo_path),
            "tts_generation": tts_gen_info,
            "bgm_file": str(bgm_path) if bgm_path else "",
            "subtitle_ass_file": ass_path_str,
            "subtitle_srt_file": srt_path_str,
            "subtitle_style": sub_style if want_subs else "",
            "subtitle_cues": subtitle_cues,
            "output_files": out_files,
        }
        if bgm_gen_info:
            design_payload["bgm_generation"] = bgm_gen_info

        return {
            "primary_output": str(final_mp4),
            "critic_report": critic_report,
            "design_json": design_payload,
        }

    async def _run_subtitle_burn_mode(
        self,
        task_id: str,
        version: int,
        preset: dict[str, Any],
        instruction: str,
        video_files: list[Path],
    ) -> dict[str, Any]:
        """Generate aligned commercial ASS/SRT subtitles and burn into an existing MP4."""
        source_video = video_files[0]
        media_info = probe_media_info(source_video)
        clip_duration = max(2.0, float(media_info.get("duration") or 6.0))
        vid_w = int(media_info.get("width") or 1280)
        vid_h = int(media_info.get("height") or 720)
        sub_style = _select_subtitle_style(instruction)

        explicit_text = _extract_explicit_voiceover_text(instruction)
        if explicit_text:
            script = explicit_text
        else:
            sys_prompt = str(
                preset.get("system_prompt")
                or "你是资深商业广告字幕文案总监。请根据视频主题撰写适合画面节奏的多句简洁中文商业字幕文案（用逗号或句号断句，总字数不超过 45 字）。只输出纯文案正文，不要包含时间轴或额外解释。"
            ).strip()
            script = await generate_role_text(
                system_prompt=sys_prompt,
                user_prompt=f"视频时长约 {clip_duration:.1f} 秒，画幅 {vid_w}x{vid_h}。字幕需求：{instruction}",
                max_tokens=300,
            )
            script = re.sub(r"[#*`\n]+", "，", script).strip(" ，")

        max_chars = 14 if vid_h > vid_w else 18
        sub_start = 0.45
        sub_dur = max(1.2, clip_duration - 0.95)
        cues = build_subtitle_cues(script=script, start_sec=sub_start, duration_sec=sub_dur, max_chars=max_chars)

        ass_path = (settings.outputs_dir / f"{task_id}_v{version}.ass").resolve()
        srt_path = (settings.outputs_dir / f"{task_id}_v{version}.srt").resolve()
        generate_subtitle_files(
            cues=cues,
            width=vid_w,
            height=vid_h,
            style=sub_style,
            output_ass=ass_path,
            output_srt=srt_path,
        )

        final_mp4 = (settings.outputs_dir / f"{task_id}_v{version}.mp4").resolve()
        burn_subtitles_to_video(video_path=source_video, ass_path=ass_path, output_path=final_mp4)

        return {
            "primary_output": str(final_mp4),
            "critic_report": f"商业级自动字幕烧录完成（风格：{sub_style}，共 {len(cues)} 条字幕）。",
            "design_json": {
                "video_mode": "subtitle_burn",
                "source_video": str(source_video),
                "duration_sec": round(clip_duration, 2),
                "subtitle_script": script,
                "subtitle_style": sub_style,
                "subtitle_cues": cues,
                "subtitle_ass_file": str(ass_path),
                "subtitle_srt_file": str(srt_path),
                "output_files": {
                    "mp4": str(final_mp4),
                    "ass": str(ass_path),
                    "srt": str(srt_path),
                },
            },
        }

    async def run(
        self,
        task_id: str,
        version: int,
        preset: dict[str, Any],
        instruction: str,
        active_files: list[str],
        current_design: dict[str, Any] | None = None,
        history: list[dict[str, Any]] | None = None,
        is_revision: bool = False,
    ) -> dict[str, Any]:
        """Run prompt_pack, api_generate, or bgm_mix video creation workflow."""
        video_mode = str(preset.get("video_mode") or "prompt_pack").strip().lower()
        generate_keyframes = bool(preset.get("generate_keyframes", True))

        image_files, video_files, audio_files, doc_snippets = self._split_media_files(active_files)

        if video_mode == "bgm_mix":
            if not video_files:
                raise ValueError("missing_video_file")
            return await self._run_bgm_mix_mode(
                task_id=task_id,
                version=version,
                preset=preset,
                instruction=instruction,
                video_files=video_files,
                audio_files=audio_files,
            )

        if video_mode == "voiceover_mix":
            if not video_files:
                raise ValueError("missing_video_file")
            return await self._run_voiceover_mix_mode(
                task_id=task_id,
                version=version,
                preset=preset,
                instruction=instruction,
                video_files=video_files,
                audio_files=audio_files,
            )

        if video_mode == "subtitle_burn":
            if not video_files:
                raise ValueError("missing_video_file")
            return await self._run_subtitle_burn_mode(
                task_id=task_id,
                version=version,
                preset=preset,
                instruction=instruction,
                video_files=video_files,
            )

        llm_instruction = instruction
        if doc_snippets:
            llm_instruction = f"{instruction}\n\n" + "\n\n".join(doc_snippets)

        clean_current = None
        if isinstance(current_design, dict):
            clean_current = {
                k: v
                for k, v in current_design.items()
                if k not in {"output_files", "video_generation", "bgm_generation", "bgm_file", "prompt_file", "keyframe_file"}
            }

        storyboard = await generate_design_json(
            preset=preset,
            instruction=llm_instruction,
            current_design=clean_current,
            history=history,
            is_revision=is_revision,
        )

        shots = storyboard.get("shots")
        if not isinstance(shots, list) or not shots:
            shots = [
                {
                    "shot_no": 1,
                    "duration_sec": 6,
                    "camera_movement": "Slow cinematic push-in & subtle orbit",
                    "visual_desc": instruction,
                    "audio_and_voiceover": "清脆环境音搭配轻柔背景旋律",
                    "prompt_en": f"Commercial cinematic shot of {instruction[:120]}, smooth slow push-in, crystal sharp detail, volumetric sunlight, 4k photorealistic.",
                    "prompt_zh": f"{instruction}，电影级商业棚拍光影，缓慢推进特写，画质细腻真实。",
                }
            ]
            storyboard["shots"] = shots

        aspect_ratio = str(storyboard.get("aspect_ratio") or preset.get("default_aspect_ratio") or "16:9").strip()
        storyboard["aspect_ratio"] = aspect_ratio
        first_shot = shots[0] if isinstance(shots[0], dict) else {}

        # Prepare first-frame keyframe image (use user image if supplied, else generate via T2I)
        keyframe_path: Path | None = None
        if image_files:
            keyframe_path = image_files[0]
        elif generate_keyframes or video_mode == "api_generate":
            w, h = _canvas_from_aspect(aspect_ratio)
            kf_target = (settings.outputs_dir / f"{task_id}_v{version}_keyframe.png").resolve()
            kf_prompt = str(first_shot.get("prompt_en") or first_shot.get("visual_desc") or instruction).strip()
            keyframe_path = await generate_background_image(
                prompt=kf_prompt,
                width=w,
                height=h,
                output_path=kf_target,
            )

        # Write Markdown prompt pack (always includes Suno/Udio/Hailuo BGM chapter)
        prompts_md_path = (settings.outputs_dir / f"{task_id}_v{version}_video_prompts.md").resolve()
        md_content = _render_prompts_markdown(
            task_id=task_id,
            version=version,
            preset=preset,
            instruction=instruction,
            storyboard=storyboard,
            keyframe_path=keyframe_path,
        )
        prompts_md_path.parent.mkdir(parents=True, exist_ok=True)
        prompts_md_path.write_text(md_content, encoding="utf-8")

        output_files: dict[str, Any] = {
            "prompts_md": str(prompts_md_path),
        }
        if keyframe_path is not None:
            output_files["keyframe"] = str(keyframe_path)

        video_gen_info: dict[str, Any] = {}
        bgm_gen_info: dict[str, Any] = {}
        bgm_path_str = ""

        if video_mode == "api_generate":
            raw_mp4_path = (settings.outputs_dir / f"{task_id}_v{version}_raw.mp4").resolve()
            final_mp4_path = (settings.outputs_dir / f"{task_id}_v{version}.mp4").resolve()
            video_prompt = str(first_shot.get("prompt_en") or first_shot.get("prompt_zh") or instruction).strip()
            camera_hint = str(first_shot.get("camera_movement") or "").strip()
            if camera_hint and camera_hint.lower() not in video_prompt.lower():
                video_prompt = f"{video_prompt}, {camera_hint}"
            duration_sec = int(first_shot.get("duration_sec") or 6)
            duration_sec = 6 if duration_sec not in (6, 10) else duration_sec

            video_gen_info = await generate_video_clip(
                prompt=video_prompt,
                output_path=raw_mp4_path,
                first_frame_path=keyframe_path,
                duration=duration_sec,
            )

            raw_info = probe_media_info(raw_mp4_path)
            clip_duration = max(3.0, float(raw_info.get("duration") or duration_sec))
            keep_original_sfx = _parse_keep_original_sfx(instruction)

            if audio_files:
                bgm_file = audio_files[0]
                bgm_gen_info = {
                    "output_path": str(bgm_file),
                    "used_mock": False,
                    "provider": "user_audio_upload",
                    "model": "",
                    "fallback_reason": "",
                }
            else:
                bgm_prompt = _normalize_bgm_prompt(
                    str(storyboard.get("bgm_prompt_en") or ""),
                    fallback_context=f"{storyboard.get('title', '')} {storyboard.get('style_summary', instruction)}",
                )
                bgm_target = (settings.outputs_dir / f"{task_id}_v{version}_bgm.mp3").resolve()
                bgm_gen_info = await generate_bgm(
                    prompt=bgm_prompt,
                    duration_sec=clip_duration,
                    output_path=bgm_target,
                )
                bgm_file = Path(bgm_gen_info["output_path"])

            bgm_path_str = str(bgm_file)
            mix_bgm_with_video(
                video_path=raw_mp4_path,
                bgm_path=bgm_file,
                output_path=final_mp4_path,
                keep_original_sfx=keep_original_sfx,
            )

            primary_output = str(final_mp4_path)
            output_files["raw_mp4"] = str(raw_mp4_path)
            output_files["bgm"] = bgm_path_str
            output_files["mp4"] = primary_output

            v_note = (
                f"视频降级推镜（{video_gen_info.get('fallback_reason', '')}）"
                if video_gen_info.get("used_mock")
                else f"MiniMax ({video_gen_info.get('model')}) 出片"
            )
            a_note = (
                f"配乐降级和弦（{bgm_gen_info.get('fallback_reason', '')}）"
                if bgm_gen_info.get("used_mock")
                else f"配乐（{bgm_gen_info.get('provider')}）"
            )
            critic_report = f"视频与配乐双轨混音交付完成：{v_note}；{a_note}。"
        else:
            zip_path = (settings.outputs_dir / f"{task_id}_v{version}.zip").resolve()
            bundle_files = [prompts_md_path]
            if keyframe_path is not None and keyframe_path.exists():
                bundle_files.append(keyframe_path)
            export_images_to_zip(bundle_files, zip_path)
            primary_output = str(zip_path)
            output_files["zip"] = primary_output
            critic_report = f"已生成 {len(shots)} 镜头中英文视频提示词与 BGM 配乐手册及首帧图包（.zip）。"

        saved_design: dict[str, Any] = {
            "video_mode": video_mode,
            "title": storyboard.get("title", ""),
            "aspect_ratio": aspect_ratio,
            "style_summary": storyboard.get("style_summary", ""),
            "bgm_prompt_en": storyboard.get("bgm_prompt_en", ""),
            "shots": shots,
            "prompt_file": str(prompts_md_path),
            "keyframe_file": str(keyframe_path) if keyframe_path else "",
            "bgm_file": bgm_path_str,
            "output_files": output_files,
        }
        if video_gen_info:
            saved_design["video_generation"] = video_gen_info
        if bgm_gen_info:
            saved_design["bgm_generation"] = bgm_gen_info

        return {
            "primary_output": primary_output,
            "critic_report": critic_report,
            "design_json": saved_design,
        }
