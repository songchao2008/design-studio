"""Configuration loader and Windows-safe path initialization."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv


BASE_DIR: Path = Path(__file__).resolve().parent.parent


def _parse_bool(value: str | None, default: bool = False) -> bool:
    """Parse boolean environment strings safely."""
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _resolve_path(raw_path: str | None, default_relative: str) -> Path:
    """Resolve a path relative to BASE_DIR if not absolute."""
    target = Path(raw_path.strip()) if raw_path and raw_path.strip() else Path(default_relative)
    if not target.is_absolute():
        target = BASE_DIR / target
    return target.resolve()


@dataclass(frozen=True)
class Settings:
    """Centralized runtime settings for Design Studio Engine."""

    base_dir: Path
    presets_dir: Path
    templates_dir: Path
    outputs_dir: Path
    db_path: Path

    llm_base_url: str
    llm_api_key: str
    llm_model: str

    vlm_base_url: str
    vlm_api_key: str
    vlm_model: str

    image_provider: str
    image_base_url: str
    image_api_base_url: str
    image_api_key: str
    image_model: str
    image_area: str
    cutout_api_url: str
    use_mock_image: bool

    video_provider: str
    video_base_url: str
    video_api_key: str
    video_model: str
    use_mock_video: bool

    music_provider: str
    music_base_url: str
    music_api_key: str
    music_model: str
    use_mock_music: bool

    tts_provider: str
    tts_base_url: str
    tts_api_key: str
    tts_model: str
    tts_voice: str
    use_mock_tts: bool

    design_engine_url: str
    engine_host: str
    engine_port: int


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load .env configuration, initialize required directories, and return Settings."""
    env_file = BASE_DIR / ".env"
    if env_file.exists():
        load_dotenv(dotenv_path=env_file, override=False, encoding="utf-8")

    presets_dir = (BASE_DIR / "presets").resolve()
    templates_dir = (BASE_DIR / "renderers" / "templates").resolve()
    outputs_dir = (BASE_DIR / "outputs").resolve()
    db_path = _resolve_path(os.getenv("DB_PATH"), "outputs/design_studio.db")

    outputs_dir.mkdir(parents=True, exist_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    presets_dir.mkdir(parents=True, exist_ok=True)
    templates_dir.mkdir(parents=True, exist_ok=True)

    llm_base_url = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").strip()
    llm_api_key = os.getenv("LLM_API_KEY", "").strip()
    image_base_url = (
        os.getenv("IMAGE_BASE_URL")
        or os.getenv("IMAGE_API_BASE_URL")
        or "https://api.minimax.chat/v1"
    ).strip()
    image_api_key = os.getenv("IMAGE_API_KEY", "").strip() or llm_api_key
    video_base_url = (
        os.getenv("VIDEO_BASE_URL", "").strip()
        or image_base_url
        or llm_base_url
    ).rstrip("/")
    video_api_key = os.getenv("VIDEO_API_KEY", "").strip() or llm_api_key
    music_base_url = (
        os.getenv("MUSIC_BASE_URL", "").strip()
        or video_base_url
        or llm_base_url
    ).rstrip("/")
    music_api_key = os.getenv("MUSIC_API_KEY", "").strip() or llm_api_key
    tts_base_url = (
        os.getenv("TTS_BASE_URL", "").strip()
        or "https://token-plan.cn-beijing.maas.aliyuncs.com"
    ).rstrip("/")
    tts_api_key = os.getenv("TTS_API_KEY", "").strip() or llm_api_key

    return Settings(
        base_dir=BASE_DIR,
        presets_dir=presets_dir,
        templates_dir=templates_dir,
        outputs_dir=outputs_dir,
        db_path=db_path,
        llm_base_url=llm_base_url,
        llm_api_key=llm_api_key,
        llm_model=os.getenv("LLM_MODEL", "gpt-4o-mini").strip(),
        vlm_base_url=os.getenv("VLM_BASE_URL", "https://api.openai.com/v1").strip(),
        vlm_api_key=os.getenv("VLM_API_KEY", "").strip(),
        vlm_model=os.getenv("VLM_MODEL", "gpt-4o-mini").strip(),
        image_provider=os.getenv("IMAGE_PROVIDER", "minimax").strip().lower(),
        image_base_url=image_base_url,
        image_api_base_url=image_base_url,
        image_api_key=image_api_key,
        image_model=os.getenv("IMAGE_MODEL", "image-01").strip(),
        image_area=os.getenv("IMAGE_AREA", "2K").strip(),
        cutout_api_url=os.getenv("CUTOUT_API_URL", "").strip(),
        use_mock_image=_parse_bool(os.getenv("USE_MOCK_IMAGE"), default=False),
        video_provider=os.getenv("VIDEO_PROVIDER", "minimax").strip().lower(),
        video_base_url=video_base_url,
        video_api_key=video_api_key,
        video_model=os.getenv("VIDEO_MODEL", "MiniMax-Hailuo-02").strip(),
        use_mock_video=_parse_bool(os.getenv("USE_MOCK_VIDEO"), default=False),
        music_provider=os.getenv("MUSIC_PROVIDER", "minimax").strip().lower(),
        music_base_url=music_base_url,
        music_api_key=music_api_key,
        music_model=os.getenv("MUSIC_MODEL", "music-1.5").strip(),
        use_mock_music=_parse_bool(os.getenv("USE_MOCK_MUSIC"), default=False),
        tts_provider=os.getenv("TTS_PROVIDER", "qwen").strip().lower(),
        tts_base_url=tts_base_url,
        tts_api_key=tts_api_key,
        tts_model=os.getenv("TTS_MODEL", "qwen-audio-3.0-tts-plus").strip(),
        tts_voice=os.getenv("TTS_VOICE", "longanlingxin").strip() or "longanlingxin",
        use_mock_tts=_parse_bool(os.getenv("USE_MOCK_TTS"), default=False),
        design_engine_url=os.getenv("DESIGN_ENGINE_URL", "http://127.0.0.1:8765").strip().rstrip("/"),
        engine_host=os.getenv("ENGINE_HOST", "127.0.0.1").strip(),
        engine_port=int(os.getenv("ENGINE_PORT", "8765").strip()),
    )


settings: Settings = get_settings()
