from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"

load_dotenv(BASE_DIR / ".env")


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _int(name: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    raw = _env(name)
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "y", "on", "да", "д"}


def _list(name: str) -> list[str]:
    raw = _env(name)
    if not raw:
        return []
    parts = re.split(r"[,;\n]+", raw)
    return [p.strip() for p in parts if p.strip()]


@dataclass
class Config:
    # Kwork
    kwork_login: str
    kwork_password: str
    kwork_cookie: str
    allow_anonymous: bool

    # Telegram
    telegram_bot_token: str
    telegram_chat_id: str

    # Мониторинг
    poll_interval: int
    max_pages: int
    keywords_include: list[str]
    keywords_exclude: list[str]
    categories: list[str]
    description_limit: int
    send_startup_message: bool

    # ИИ-скрининг (OpenAI-compatible API: OpenRouter/DeepSeek/Groq/Ollama...)
    ai_enabled: bool = False
    ai_api_key: str = ""
    ai_base_url: str = "https://openrouter.ai/api/v1"
    ai_model: str = "z-ai/glm-5.3:free"
    ai_fallback_model: str = "google/gemma-4-31b-it:free"
    ai_min_score: int = 6
    ai_daily_limit: int = 40
    ai_timeout: int = 60
    ai_on_error: str = "pass"
    ai_profile_file: str = "user_profile.md"

    @classmethod
    def load(cls) -> "Config":
        return cls(
            kwork_login=_env("KWORK_LOGIN"),
            kwork_password=_env("KWORK_PASSWORD"),
            kwork_cookie=_env("KWORK_COOKIE"),
            allow_anonymous=_bool("ALLOW_ANONYMOUS", True),
            telegram_bot_token=_env("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=_env("TELEGRAM_CHAT_ID"),
            poll_interval=_int("POLL_INTERVAL_SECONDS", 120, minimum=30, maximum=3600),
            max_pages=_int("MAX_PAGES", 3, minimum=1, maximum=20),
            keywords_include=_list("KEYWORDS_INCLUDE"),
            keywords_exclude=_list("KEYWORDS_EXCLUDE"),
            categories=_list("CATEGORIES"),
            description_limit=_int("DESCRIPTION_LIMIT", 900, minimum=100, maximum=3500),
            send_startup_message=_bool("SEND_STARTUP_MESSAGE", True),
            ai_enabled=_bool("AI_ENABLED", False),
            ai_api_key=_env("OPENROUTER_API_KEY") or _env("AI_API_KEY"),
            ai_base_url=(
                _env("AI_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
                or "https://openrouter.ai/api/v1"
            ),
            ai_model=_env("AI_MODEL", "z-ai/glm-5.3:free") or "z-ai/glm-5.3:free",
            ai_fallback_model=_env("AI_FALLBACK_MODEL", "google/gemma-4-31b-it:free"),
            ai_min_score=_int("AI_MIN_SCORE", 6, minimum=0, maximum=10),
            ai_daily_limit=_int("AI_DAILY_LIMIT", 40, minimum=0, maximum=10000),
            ai_timeout=_int("AI_TIMEOUT_SECONDS", 60, minimum=5, maximum=600),
            ai_on_error=(
                "drop"
                if _env("AI_ON_ERROR", "pass").lower() in {"drop", "skip", "omit"}
                else "pass"
            ),
            ai_profile_file=_env("AI_PROFILE_FILE", "user_profile.md") or "user_profile.md",
        )
