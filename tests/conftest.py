"""테스트가 개발자의 .env(실제 키·웹훅·비밀번호)를 쓰지 않게 막는다."""
import pytest

from patchcard.config import settings

SAFE = {"gemini_api_key": "", "groq_api_key": "", "groq_model": "", "discord_webhook_url": "",
        "discord_test_webhook_url": "", "app_password": "", "session_secret": "", "cron_token": "", "require_auth": False, "github_oidc_repo": "",
        "llm_max_calls": 60}


@pytest.fixture(autouse=True)
def isolate_settings():
    saved = {k: getattr(settings, k) for k in SAFE}
    for k, v in SAFE.items():
        object.__setattr__(settings, k, v)
    yield
    for k, v in saved.items():
        object.__setattr__(settings, k, v)
