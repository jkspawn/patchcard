"""환경 변수 설정. 비밀 값은 .env에만 둔다."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    database_url: str = field(
        default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///./data/patchcard.db")
    )
    steam_country: str = field(default_factory=lambda: os.getenv("STEAM_COUNTRY", "KR"))
    http_timeout: float = field(default_factory=lambda: float(os.getenv("HTTP_TIMEOUT", "15")))


settings = Settings()
