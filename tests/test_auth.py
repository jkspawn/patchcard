import pytest
from fastapi.testclient import TestClient

from patchcard.auth import COOKIE, MAX_AGE, Auth
from patchcard.web import create_app
from tests.fakerender import FakeRenderer
from tests.fakesteam import FakeSteam


def make(tmp_path, password="s3cret"):
    app = create_app(database_url=f"sqlite:///{tmp_path / 't.db'}", http_client=FakeSteam().client(),
                     sleep=lambda s: None, providers=[], run_executor=lambda fn: fn(),
                     renderer=FakeRenderer(), webhooks={}, auth_password=password)
    return TestClient(app, follow_redirects=False)


def test_pages_redirect_to_login(tmp_path):
    c = make(tmp_path)
    r = c.get("/runs/1/review")
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/runs/1/review"
    assert c.get("/cards/x.png").status_code == 303
    assert c.post("/runs", data={"goal": ""}).status_code == 401
    assert c.post("/items/x/approve").status_code == 401


def test_htmx_request_gets_hx_redirect(tmp_path):
    c = make(tmp_path)
    r = c.post("/watchlist/search", data={"term": "x"}, headers={"HX-Request": "true"})
    assert r.status_code == 401 and r.headers["HX-Redirect"] == "/login"


def test_public_paths(tmp_path):
    c = make(tmp_path)
    assert c.get("/healthz").json() == {"ok": True}
    assert c.get("/login").status_code == 200
    assert c.post("/api/runs", json={}).status_code == 503  # cron 토큰으로 따로 막힘


def test_login_flow_and_logout(tmp_path):
    c = make(tmp_path)
    r = c.post("/login", data={"password": "wrong", "next": "/runs"})
    assert r.status_code == 401 and "맞지 않아요" in r.text
    r = c.post("/login", data={"password": "s3cret", "next": "/watchlist"})
    assert r.status_code == 303 and r.headers["location"] == "/watchlist"
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert c.get("/watchlist").status_code == 200
    assert "로그아웃" in c.get("/watchlist").text
    c.post("/logout")
    assert c.get("/watchlist").status_code == 303


@pytest.mark.parametrize("nxt", ["https://evil.test/", "//evil.test", "/\\evil.test"])
def test_no_open_redirect(tmp_path, nxt):
    c = make(tmp_path)
    r = c.post("/login", data={"password": "s3cret", "next": nxt})
    assert r.headers["location"] == "/runs"


def test_lockout_after_five_failures(tmp_path):
    c = make(tmp_path)
    for _ in range(5):
        c.post("/login", data={"password": "nope"})
    r = c.post("/login", data={"password": "s3cret"})
    assert r.status_code == 429 and "10분" in r.text


def test_forged_or_expired_tokens():
    clock = [1_000_000.0]
    a = Auth("pw", now=lambda: clock[0])
    tok = a.issue()
    assert a.valid(tok)
    assert not a.valid(tok[:-1] + ("0" if tok[-1] != "0" else "1"))
    assert not a.valid("garbage") and not a.valid(None)
    assert not Auth("other-pw", now=lambda: clock[0]).valid(tok)  # 비밀번호를 바꾸면 무효
    clock[0] += MAX_AGE + 1
    assert not a.valid(tok)


def test_disabled_auth_shows_warning(tmp_path):
    c = make(tmp_path, password="")
    r = c.get("/watchlist")
    assert r.status_code == 200 and "인증이 꺼져 있어요" in r.text
    assert c.get("/login").status_code == 303


def test_require_auth_refuses_to_start_without_password(tmp_path):
    from patchcard.config import settings
    object.__setattr__(settings, "require_auth", True)
    with pytest.raises(RuntimeError, match="APP_PASSWORD"):
        make(tmp_path, password="")
    make(tmp_path, password="pw")  # 비밀번호가 있으면 뜬다


def test_client_ip_uses_proxy_appended_value(tmp_path):
    from starlette.requests import Request
    from patchcard.auth import client_ip
    req = Request({"type": "http", "headers": [(b"x-forwarded-for", b"6.6.6.6, 203.0.113.9")], "client": ("10.0.0.1", 1)})
    assert client_ip(req) == "203.0.113.9"  # 클라이언트가 위조한 맨 앞 값이 아니라 프록시가 붙인 값


def test_normalize_db_url():
    from patchcard.db import normalize_url
    assert normalize_url("postgres://u:p@h/db?sslmode=require") == "postgresql+psycopg://u:p@h/db?sslmode=require"
    assert normalize_url("postgresql://u@h/db").startswith("postgresql+psycopg://")
    assert normalize_url("sqlite:///x.db") == "sqlite:///x.db"


def test_cron_token_tolerates_pasted_whitespace(tmp_path):
    from patchcard.config import settings
    object.__setattr__(settings, "cron_token", "tok-123")
    c = make(tmp_path)
    assert c.post("/api/runs", json={}, headers={"X-Cron-Token": " tok-123 "}).status_code == 202
    assert c.post("/api/runs", json={}, headers={"X-Cron-Token": "tok-12"}).status_code == 403


def test_secret_env_values_are_stripped(monkeypatch):
    from patchcard.config import Settings
    monkeypatch.setenv("CRON_TOKEN", "abc\n")
    monkeypatch.setenv("APP_PASSWORD", "  pw \r\n")
    s = Settings()
    assert s.cron_token == "abc" and s.app_password == "pw"
