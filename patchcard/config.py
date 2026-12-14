"""환경 변수 설정. 비밀 값은 .env에만 둔다."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _secret(name: str) -> str:
    """비밀 값은 앞뒤 공백·줄바꿈을 뗀다. 대시보드에 붙여 넣을 때 보이지 않는 줄바꿈이 섞이는 일이 흔하다."""
    return os.getenv(name, "").strip()


@dataclass(frozen=True)
class Settings:
    database_url: str = field(
        default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///./data/patchcard.db").strip()
    )
    steam_country: str = field(default_factory=lambda: os.getenv("STEAM_COUNTRY", "KR"))
    http_timeout: float = field(default_factory=lambda: float(os.getenv("HTTP_TIMEOUT", "15")))
    gemini_api_key: str = field(default_factory=lambda: _secret("GEMINI_API_KEY"))
    gemini_model: str = field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"))
    groq_api_key: str = field(default_factory=lambda: _secret("GROQ_API_KEY"))
    groq_model: str = field(default_factory=lambda: os.getenv("GROQ_MODEL", ""))
    llm_max_calls: int = field(default_factory=lambda: int(os.getenv("LLM_MAX_CALLS", "60")))
    discord_webhook_url: str = field(default_factory=lambda: _secret("DISCORD_WEBHOOK_URL"))
    discord_test_webhook_url: str = field(default_factory=lambda: _secret("DISCORD_TEST_WEBHOOK_URL"))
    app_password: str = field(default_factory=lambda: _secret("APP_PASSWORD"))
    session_secret: str = field(default_factory=lambda: _secret("SESSION_SECRET"))
    # 배포 환경에서 1로 둔다: APP_PASSWORD가 없으면 서버가 아예 뜨지 않게 해서 인증 없이 공개되는 사고를 막는다
    require_auth: bool = field(default_factory=lambda: os.getenv("REQUIRE_AUTH", "") in ("1", "true", "yes"))
    # 정기 실행을 허용할 GitHub 저장소 (OIDC). 비밀 값이 아니다. 예: jkspawn/patchcard
    github_oidc_repo: str = field(default_factory=lambda: os.getenv("GITHUB_OIDC_REPO", "").strip())
    cron_token: str = field(default_factory=lambda: _secret("CRON_TOKEN"))


settings = Settings()
