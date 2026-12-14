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
