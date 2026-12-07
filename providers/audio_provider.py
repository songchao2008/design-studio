"""Audio generation (MiniMax Music + numpy chord fallback) and dual-track ffmpeg mixer."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import numpy as np

from core.config import settings

logger = logging.getLogger(__name__)


def _synthesize_ambient_chord_wav(duration_sec: float, output_path: Path) -> Path:
    """Synthesize a warm, gentle stereo ambient pad chord progression as fallback BGM."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    sample_rate = 44100
    dur = max(2.0, float(duration_sec))
    total_samples = int(dur * sample_rate)
    t = np.linspace(0.0, dur, total_samples, endpoint=False, dtype=np.float64)

    # Warm minimal piano/pad chord progression: Cmaj9 -> Am9 -> Fmaj7 -> G6
    chords = [
        (261.63, 329.63, 392.00, 493.88, 587.33),
        (220.00, 261.63, 329.63, 392.00, 493.88),
        (174.61, 220.00, 261.63, 329.63, 392.00),
        (196.00, 246.94, 293.66, 329.63, 392.00),
    ]
    segment_len = dur / len(chords)

    left = np.zeros(total_samples, dtype=np.float64)
    right = np.zeros(total_samples, dtype=np.float64)

    for idx, freqs in enumerate(chords):
        start_t = idx * segment_len
        end_t = (idx + 1) * segment_len
        # Smooth crossfade window around each chord boundary
        fade_edge = min(0.45, segment_len * 0.28)
        env = np.clip((t - (start_t - fade_edge * 0.5)) / max(0.05, fade_edge), 0.0, 1.0) * np.clip(
            ((end_t + fade_edge * 0.5) - t) / max(0.05, fade_edge), 0.0, 1.0
        )
        # Gentle slow attack breath
        breath = 0.72 + 0.28 * np.sin(2.0 * np.pi * 0.35 * t + idx * 0.8)

        chord_wave_l = np.zeros(total_samples, dtype=np.float64)
        chord_wave_r = np.zeros(total_samples, dtype=np.float64)
        for n, f in enumerate(freqs):
            weight = 1.0 / (1.0 + 0.35 * n)
            # Subtle stereo detune for rich ambient width
            chord_wave_l += weight * (
                np.sin(2.0 * np.pi * (f - 0.18) * t) + 0.22 * np.sin(2.0 * np.pi * (f * 2.0) * t)
            )
            chord_wave_r += weight * (
                np.sin(2.0 * np.pi * (f + 0.18) * t) + 0.22 * np.sin(2.0 * np.pi * (f * 2.0) * t)
            )

        left += env * breath * chord_wave_l
        right += env * breath * chord_wave_r

    # Normalize softly and apply master fade-in / fade-out
    peak = max(1e-6, float(np.max(np.abs(np.concatenate([left, right])))))
    left = (left / peak) * 0.42
    right = (right / peak) * 0.42

    master_fade_in = min(int(0.5 * sample_rate), total_samples // 4)
    master_fade_out = min(int(0.9 * sample_rate), total_samples // 3)
    if master_fade_in > 0:
        ramp_in = np.linspace(0.0, 1.0, master_fade_in)
        left[:master_fade_in] *= ramp_in
        right[:master_fade_in] *= ramp_in
    if master_fade_out > 0:
        ramp_out = np.linspace(1.0, 0.0, master_fade_out)
        left[-master_fade_out:] *= ramp_out
        right[-master_fade_out:] *= ramp_out

    stereo = np.stack([left, right], axis=1)
    pcm16 = np.clip(stereo * 32767.0, -32768, 32767).astype("<i2")

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    target.write_bytes(buf.getvalue())
    return target


async def _call_minimax_music_api(prompt: str, output_path: Path) -> Path:
    """Call MiniMax instrumental music_generation API and write returned audio bytes."""
    base_url = settings.music_base_url.rstrip("/")
    api_key = settings.music_api_key
    model = settings.music_model

    clean_prompt = (prompt or "Warm minimalist ambient piano background music").strip()
    if "instrumental" not in clean_prompt.lower():
        clean_prompt = f"{clean_prompt}, Instrumental, no vocals"

    payload = {
        "model": model,
        "prompt": clean_prompt[:1800],
        "is_instrumental": True,
        "audio_setting": {
            "sample_rate": 44100,
            "bitrate": 256000,
            "format": "mp3",
        },
        "output_format": "url",
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(f"{base_url}/music_generation", headers=headers, json=payload)
        data = resp.json()
        base_resp = data.get("base_resp") or {}
        if resp.status_code >= 400 or base_resp.get("status_code", 0) != 0:
            err_msg = base_resp.get("status_msg") or resp.text[:300]
            raise RuntimeError(
                f"MiniMax music_generation 提交失败 (code={base_resp.get('status_code', resp.status_code)}): {err_msg}"
            )

        audio_field = str((data.get("data") or {}).get("audio") or "").strip()
        if not audio_field:
            raise RuntimeError(f"MiniMax music_generation 未返回音频数据: {data}")

        if audio_field.startswith("http://") or audio_field.startswith("https://"):
            dl = await client.get(audio_field, timeout=120.0)
            dl.raise_for_status()
            audio_bytes = dl.content
        else:
            audio_bytes = bytes.fromhex(audio_field)

    if len(audio_bytes) < 512:
        raise RuntimeError("MiniMax music_generation 返回音频字节过小")

    target = Path(output_path).with_suffix(".mp3")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(audio_bytes)
    return target


async def generate_bgm(
    prompt: str,
    duration_sec: float,
    output_path: Path,
) -> dict[str, Any]:
    """Generate instrumental BGM via MiniMax Music API or numpy ambient chord fallback."""
    target = Path(output_path)

    if settings.use_mock_music or settings.music_provider == "mock":
        reason = "配置启用了 USE_MOCK_MUSIC=true 或 MUSIC_PROVIDER=mock"
        wav_path = _synthesize_ambient_chord_wav(duration_sec, target.with_suffix(".wav"))
        return {
            "output_path": str(wav_path),
            "used_mock": True,
            "provider": "numpy_ambient_synth",
            "model": settings.music_model,
            "fallback_reason": reason,
        }

    if not settings.music_api_key:
        reason = "未配置 MUSIC_API_KEY / LLM_API_KEY，自动降级为本地温暖氛围和弦"
        wav_path = _synthesize_ambient_chord_wav(duration_sec, target.with_suffix(".wav"))
        return {
            "output_path": str(wav_path),
            "used_mock": True,
            "provider": "numpy_ambient_synth",
            "model": settings.music_model,
            "fallback_reason": reason,
        }

    try:
        if settings.music_provider == "minimax":
            saved_mp3 = await _call_minimax_music_api(prompt=prompt, output_path=target)
            return {
                "output_path": str(saved_mp3),
                "used_mock": False,
                "provider": "minimax",
                "model": settings.music_model,
                "fallback_reason": "",
            }
        raise ValueError(f"不支持的音乐供应商: {settings.music_provider}")
    except Exception as exc:
        reason = f"真实音乐接口不可用或配额受限，已自动降级为本地温暖和弦配乐：{exc}"
        logger.warning(reason)
        wav_path = _synthesize_ambient_chord_wav(duration_sec, target.with_suffix(".wav"))
        return {
            "output_path": str(wav_path),
            "used_mock": True,
            "provider": "numpy_ambient_synth",
            "model": settings.music_model,
            "fallback_reason": reason,
        }


def probe_media_info(media_path: Path) -> dict[str, Any]:
    """Inspect media streams and duration via ffprobe using a Windows Chinese-path-safe ASCII copy."""
    src = Path(media_path)
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"媒体文件不存在：{src}")

    with tempfile.TemporaryDirectory(prefix="dse_probe_") as tmp_dir:
        tmp_file = Path(tmp_dir) / f"input{src.suffix.lower() or '.mp4'}"
        shutil.copy2(src, tmp_file)
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-show_entries",
                "stream=codec_type,codec_name,width,height",
                "-of",
                "json",
                str(tmp_file),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"ffprobe 检测失败：{proc.stderr.strip()}")
        info = json.loads(proc.stdout or "{}")

    streams = info.get("streams") or []
    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    duration = float((info.get("format") or {}).get("duration") or 0.0)
    return {
        "duration": duration,
        "has_video": bool(video_streams),
        "has_audio": bool(audio_streams),
        "video_codec": str(video_streams[0].get("codec_name", "")) if video_streams else "",
        "audio_codec": str(audio_streams[0].get("codec_name", "")) if audio_streams else "",
        "width": int(video_streams[0].get("width") or 0) if video_streams else 0,
        "height": int(video_streams[0].get("height") or 0) if video_streams else 0,
    }


def mix_bgm_with_video(
    video_path: Path,
    bgm_path: Path | None,
    output_path: Path,
    keep_original_sfx: bool = True,
    original_volume: float = 0.65,
    bgm_volume: float = 0.35,
    fade_in: float = 0.6,
    fade_out: float = 1.4,
    voiceover_path: Path | None = None,
    voiceover_volume: float = 1.0,
    voiceover_delay_sec: float = 0.35,
) -> Path:
    """Mix original video audio, TTS voiceover, and/or BGM cleanly via ffmpeg (1-3 tracks)."""
    src_video = Path(video_path)
    src_bgm = Path(bgm_path) if bgm_path else None
    src_vo = Path(voiceover_path) if voiceover_path else None
    target = Path(output_path)

    if not src_video.exists() or not src_video.is_file():
        raise FileNotFoundError(f"源视频不存在：{src_video}")
    if src_bgm is not None and (not src_bgm.exists() or not src_bgm.is_file()):
        raise FileNotFoundError(f"BGM 音频不存在：{src_bgm}")
    if src_vo is not None and (not src_vo.exists() or not src_vo.is_file()):
        raise FileNotFoundError(f"旁白配音文件不存在：{src_vo}")
    if src_bgm is None and src_vo is None:
        raise ValueError("mix_bgm_with_video 至少需要传入 bgm_path 或 voiceover_path 之一")

    media_info = probe_media_info(src_video)
    duration = max(0.5, float(media_info.get("duration") or 4.0))
    has_orig_audio = bool(media_info.get("has_audio", False))

    safe_fade_in = min(max(0.05, float(fade_in)), duration * 0.25)
    safe_fade_out = min(max(0.05, float(fade_out)), duration * 0.35)
    fade_out_start = max(0.0, duration - safe_fade_out)
    has_vo = src_vo is not None
    eff_bgm_vol = min(float(bgm_volume), 0.24) if has_vo else float(bgm_volume)
    eff_orig_vol = min(float(original_volume), 0.45) if has_vo else float(original_volume)

    with tempfile.TemporaryDirectory(prefix="dse_mix_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        tmp_vid = tmp_root / f"vid{src_video.suffix.lower() or '.mp4'}"
        shutil.copy2(src_video, tmp_vid)

        input_args: list[str] = ["-i", str(tmp_vid)]
        next_idx = 1
        bgm_idx: int | None = None
        vo_idx: int | None = None

        if src_bgm is not None:
            tmp_bgm = tmp_root / f"bgm{src_bgm.suffix.lower() or '.wav'}"
            shutil.copy2(src_bgm, tmp_bgm)
            input_args.extend(["-stream_loop", "-1", "-i", str(tmp_bgm)])
            bgm_idx = next_idx
            next_idx += 1

        if src_vo is not None:
            tmp_vo = tmp_root / f"vo{src_vo.suffix.lower() or '.mp3'}"
            shutil.copy2(src_vo, tmp_vo)
            input_args.extend(["-i", str(tmp_vo)])
            vo_idx = next_idx
            next_idx += 1

        tmp_out = tmp_root / "mixed_out.mp4"

        def _build_filter_complex(use_loudnorm: bool) -> str:
            norm_stage = "loudnorm=I=-16:TP=-1.5:LRA=11," if use_loudnorm else "dynaudnorm,"
            chains: list[str] = []
            track_labels: list[str] = []

            if keep_original_sfx and has_orig_audio:
                chains.append(
                    f"[0:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"volume={eff_orig_vol:.3f}[orig]"
                )
                track_labels.append("[orig]")

            if bgm_idx is not None:
                chains.append(
                    f"[{bgm_idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"atrim=0:{duration:.3f},asetpts=PTS-STARTPTS,"
                    f"{norm_stage}"
                    f"afade=t=in:st=0:d={safe_fade_in:.3f},"
                    f"afade=t=out:st={fade_out_start:.3f}:d={safe_fade_out:.3f},"
                    f"volume={eff_bgm_vol:.3f}[bgm]"
                )
                track_labels.append("[bgm]")

            if vo_idx is not None:
                delay_ms = max(0, int(round(float(voiceover_delay_sec) * 1000)))
                delay_filter = f"adelay={delay_ms}|{delay_ms}," if delay_ms > 0 else ""
                chains.append(
                    f"[{vo_idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"{norm_stage}{delay_filter}"
                    f"volume={voiceover_volume:.3f},"
                    f"apad=whole_dur={duration:.3f},atrim=0:{duration:.3f}[vo]"
                )
                track_labels.append("[vo]")

            if len(track_labels) == 1:
                chains.append(f"{track_labels[0]}alimiter=limit=0.95[aout]")
            else:
                joined = "".join(track_labels)
                chains.append(
                    f"{joined}amix=inputs={len(track_labels)}:duration=first:dropout_transition=2:normalize=0,"
                    f"alimiter=limit=0.95[aout]"
                )
            return ";".join(chains)

        for use_loudnorm in (True, False):
            filter_complex = _build_filter_complex(use_loudnorm=use_loudnorm)
            cmd = [
                "ffmpeg",
                "-y",
                *input_args,
                "-filter_complex",
                filter_complex,
                "-map",
                "0:v:0",
                "-map",
                "[aout]",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                "-shortest",
                str(tmp_out),
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if proc.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 1024:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(tmp_out.read_bytes())
                return target
            if not use_loudnorm:
                raise RuntimeError(f"ffmpeg 混音失败：{proc.stderr[-800:]}")

    raise RuntimeError("ffmpeg 混音未产生有效输出文件")


def _synthesize_fallback_voiceover_wav(duration_sec: float, output_path: Path) -> Path:
    """Create a soft 1.5s gentle chime/tone fallback WAV when TTS API is disabled or offline."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    sample_rate = 44100
    dur = max(1.5, min(6.0, float(duration_sec)))
    n = int(dur * sample_rate)
    t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float64)
    env = np.exp(-2.2 * t) * np.clip(t / 0.05, 0.0, 1.0)
    tone = 0.20 * env * (np.sin(2.0 * np.pi * 523.25 * t) + 0.5 * np.sin(2.0 * np.pi * 659.25 * t))
    stereo = np.stack([tone, tone], axis=1)
    pcm16 = np.clip(stereo * 32767.0, -32768, 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    target.write_bytes(buf.getvalue())
    return target


def _extract_origin(base_url: str) -> str:
    parsed = urlparse((base_url or "https://token-plan.cn-beijing.maas.aliyuncs.com").strip())
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return "https://token-plan.cn-beijing.maas.aliyuncs.com"


async def _call_qwen_tts_api(
    text: str,
    output_path: Path,
    voice: str,
    instruction: str | None = None,
) -> Path:
    """Call Aliyun Token Plan qwen-audio-3.0-tts-plus SpeechSynthesizer API and save MP3."""
    origin = _extract_origin(settings.tts_base_url)
    endpoint = f"{origin}/api/v1/services/audio/tts/SpeechSynthesizer"
    headers = {
        "Authorization": f"Bearer {settings.tts_api_key}",
        "Content-Type": "application/json",
    }

    params: dict[str, Any] = {
        "voice": voice or settings.tts_voice or "longanlingxin",
        "format": "mp3",
    }
    if instruction and instruction.strip():
        params["instruction"] = instruction.strip()

    async with httpx.AsyncClient(timeout=60.0) as client:
        data: dict[str, Any] = {}
        for attempt in range(3):
            payload = {
                "model": settings.tts_model,
                "input": {"text": text.strip()},
                "parameters": dict(params),
            }
            resp = await client.post(endpoint, headers=headers, json=payload)
            if resp.status_code == 429 and attempt < 2:
                await asyncio.sleep(2.5 * (attempt + 1))
                continue
            if resp.status_code == 400 and "instruction" in params:
                params.pop("instruction", None)
                continue
            data = resp.json()
            if resp.status_code >= 400:
                raise RuntimeError(f"Qwen TTS 调用失败 ({resp.status_code}): {resp.text[:300]}")
            break

        audio_obj = (data.get("output") or {}).get("audio") or {}
        audio_url = str(audio_obj.get("url") or "").strip()
        audio_b64 = str(audio_obj.get("data") or "").strip()

        if audio_url:
            dl = await client.get(audio_url, timeout=60.0)
            dl.raise_for_status()
            audio_bytes = dl.content
        elif audio_b64:
            audio_bytes = base64.b64decode(audio_b64)
        else:
            raise RuntimeError(f"Qwen TTS 未返回音频 URL 或数据: {data}")

    if len(audio_bytes) < 512:
        raise RuntimeError("Qwen TTS 返回音频字节过小")

    target = Path(output_path).with_suffix(".mp3")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(audio_bytes)
    return target


async def generate_tts_voiceover(
    text: str,
    output_path: Path,
    voice: str | None = None,
    instruction: str | None = None,
) -> dict[str, Any]:
    """Synthesize commercial speech voiceover via Qwen TTS API or local chime fallback."""
    clean_text = (text or "").strip()
    if not clean_text:
        raise ValueError("旁白文本不能为空")

    chosen_voice = (voice or settings.tts_voice or "longanlingxin").strip()
    target = Path(output_path)

    if settings.use_mock_tts or settings.tts_provider == "mock":
        reason = "配置启用了 USE_MOCK_TTS=true 或 TTS_PROVIDER=mock"
        wav_path = _synthesize_fallback_voiceover_wav(2.5, target.with_suffix(".wav"))
        return {
            "output_path": str(wav_path),
            "used_mock": True,
            "provider": "numpy_tts_fallback",
            "model": settings.tts_model,
            "voice": chosen_voice,
            "text": clean_text,
            "fallback_reason": reason,
        }

    if not settings.tts_api_key:
        reason = "未配置 TTS_API_KEY / LLM_API_KEY，自动降级本地旁白占位音"
        wav_path = _synthesize_fallback_voiceover_wav(2.5, target.with_suffix(".wav"))
        return {
            "output_path": str(wav_path),
            "used_mock": True,
            "provider": "numpy_tts_fallback",
            "model": settings.tts_model,
            "voice": chosen_voice,
            "text": clean_text,
            "fallback_reason": reason,
        }

    try:
        if settings.tts_provider == "qwen":
            mp3_path = await _call_qwen_tts_api(
                text=clean_text,
                output_path=target,
                voice=chosen_voice,
                instruction=instruction,
            )
            return {
                "output_path": str(mp3_path),
                "used_mock": False,
                "provider": "qwen",
                "model": settings.tts_model,
                "voice": chosen_voice,
                "text": clean_text,
                "fallback_reason": "",
            }
        raise ValueError(f"不支持的 TTS 供应商: {settings.tts_provider}")
    except Exception as exc:
        reason = f"TTS 接口调用失败，已自动降级本地占位音：{exc}"
        logger.warning(reason)
        wav_path = _synthesize_fallback_voiceover_wav(2.5, target.with_suffix(".wav"))
        return {
            "output_path": str(wav_path),
            "used_mock": True,
            "provider": "numpy_tts_fallback",
            "model": settings.tts_model,
            "voice": chosen_voice,
            "text": clean_text,
            "fallback_reason": reason,
        }
