"""Sayt sozlamalari: .env yoki muhit o'zgaruvchilaridan o'qiladi."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "SearchingSystem"
    environment: Literal["dev", "prod", "test"] = "dev"
    log_level: str = "INFO"
    data_dir: Path = BASE_DIR / "data"
    # Saytning o'z ma'lumotlari (agent sessiyalari). PostgreSQL ham bo'lishi mumkin.
    web_database_url: str | None = None
    admin_token: str | None = None

    # --- bot (backend) ---
    bot_api_url: str = "http://localhost:8000"
    bot_api_key: str | None = None
    bot_admin_token: str | None = None
    bot_timeout: float = 30.0

    # --- AI agent ---
    agent_enabled: bool = True
    # openai = OpenAI-mos API (OpenAI, Gemini, DeepSeek, OpenRouter, Groq, Ollama, ...) | anthropic = Claude
    agent_provider: Literal["openai", "anthropic"] = "openai"
    agent_model: str = ""
    llm_api_key: str | None = None
    llm_base_url: str | None = None        # bo'sh = api.openai.com
    agent_temperature: float | None = None
    agent_reasoning_effort: str | None = None  # fikrlovchi modellar uchun: low | medium | high
    # faqat Claude uchun
    anthropic_api_key: str | None = None
    agent_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    agent_fallbacks: bool = True
    agent_web_search: bool = True
    agent_max_turns: int = 24
    agent_max_clips: int = 6
    agent_max_clip_seconds: int = 600
    agent_concurrency: int = 4
    agent_timeout_seconds: int = 900
    agent_rate_limit_per_hour: int = 30
    agent_search_wait_seconds: int = 150

    @field_validator("llm_api_key", "llm_base_url", "agent_reasoning_effort", "anthropic_api_key", "agent_temperature",
                     mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        return None if isinstance(v, str) and not v.strip() else v

    @property
    def database_url(self) -> str:
        return self.web_database_url or f"sqlite:///{self.data_dir / 'web.sqlite3'}"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.ensure_dirs()
    return s
