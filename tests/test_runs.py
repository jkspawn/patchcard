from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from patchcard.models import NewsItem, Run
from patchcard.seed import seed
from patchcard.web import create_app
from tests.fakellm import SmartProvider
from tests.fakerender import FakeRenderer
from tests.fakesteam import FakeSteam, news_item, ts


def recent(days_ago: int) -> int:
    d = date.today() - timedelta(days=days_ago)
    return ts(d.year, d.month, d.day)


def make(tmp_path, providers, monkeypatch=None):
    fake = FakeSteam()
    fake.news[570] = [
        news_item("p1", recent(1), title="Dota 2 Patch 7.43",
                  contents="[p]Bex & Bogg: base damage reduced from 60 to 55[/p]"),
        news_item("e1", recent(2), title="Winter Event begins", contents="[p]Join the festivities now![/p]"),
    ]
    fake.news[730] = [news_item("c1", recent(1), title="CS2 Patch", contents="[p]Fixed smoke grenade lineups[/p]")]
    app = create_app(database_url=f"sqlite:///{tmp_path / 't.db'}", http_client=fake.client(),
                     sleep=lambda s: None, providers=providers, run_executor=lambda fn: fn(),
                     renderer=FakeRenderer(), webhooks={})
    with app.state.session_factory() as s:
        seed(s)
    return fake, app, TestClient(app)


def test_full_run_to_awaiting_review(tmp_path):
    llm = SmartProvider(plan_args={"appids": [570], "days": 7, "focus": "밸런스"})
    _, app, client = make(tmp_path, [llm])
    r = client.post("/runs", data={"goal": "도타 밸런스 위주"})
    assert r.status_code == 200 and "/runs/1" in str(r.url)
    assert "awaiting_review" in r.text
    assert "영웅 밸런스 조정" in r.text and "base damage reduced from 60 to 55" in r.text
    assert "make_plan" in r.text or "plan · fake" in r.text
    with app.state.session_factory() as s:
        assert s.get(NewsItem, "p1").status == "verified"
        assert s.get(NewsItem, "e1").status == "judged"
        assert s.get(NewsItem, "c1") is None  # 계획에서 제외한 게임
        run = s.get(Run, 1)
        assert run.plan["collected"] == [570] and run.plan["focus"] == "밸런스"
    assert llm.calls == 3  # 계획 1 + 공지 2


def test_budget_partial_then_resume(tmp_path, monkeypatch):
    from patchcard import web
    monkeypatch.setattr(web.settings.__class__, "llm_max_calls", 2, raising=False)
    object.__setattr__(web.settings, "llm_max_calls", 2)
    llm = SmartProvider(plan_args={"appids": [570, 730], "days": 7, "focus": ""})
    _, app, client = make(tmp_path, [llm])
    r = client.post("/runs", data={"goal": "전체"})
    assert "partial" in r.text and "상한" in r.text and "이어서 실행" in r.text
    with app.state.session_factory() as s:
        statuses = sorted(it.status for it in s.query(NewsItem))
    assert statuses.count("cleaned") == 2  # 3건 중 1건만 분석됨

    r = client.post("/runs/1/resume")
    assert "partial" in r.text  # 다시 2회 상한: 1건 더
    r = client.post("/runs/1/resume")
    assert "awaiting_review" in r.text
    with app.state.session_factory() as s:
        assert all(it.status in ("verified", "judged") for it in s.query(NewsItem))
        assert s.get(Run, 1).plan["collected"] == [570, 730]
    object.__setattr__(web.settings, "llm_max_calls", 60)


def test_llm_outage_is_partial_and_resumable(tmp_path):
    llm = SmartProvider(plan_args={"appids": [570], "days": 7, "focus": ""}, fail_after=2)
    _, app, client = make(tmp_path, [llm])
    r = client.post("/runs", data={"goal": "도타"})
    assert "partial" in r.text and "모든 LLM 제공자 실패" in r.text
    llm.fail_after = None
    r = client.post("/runs/1/resume")
    assert "awaiting_review" in r.text


def test_no_llm_configured(tmp_path):
    _, _, client = make(tmp_path, [])
    assert "LLM이 설정되지 않았어요" in client.get("/runs").text
    r = client.post("/runs", data={"goal": ""})
    assert "partial" in r.text and "GEMINI_API_KEY" in r.text


def test_collect_failure_for_one_game_is_skipped(tmp_path):
    import httpx
    llm = SmartProvider(plan_args={"appids": [570, 730], "days": 7, "focus": ""})
    fake, app, client = make(tmp_path, [llm])
    for _ in range(3):
        fake.fail_next("GetNewsForApp", lambda r: httpx.Response(500))
    r = client.post("/runs", data={"goal": "전체"})
    assert "awaiting_review" in r.text and "수집 실패" in r.text


def test_cron_endpoint_requires_token(tmp_path):
    from patchcard import web
    _, _, client = make(tmp_path, [SmartProvider()])
    assert client.post("/api/runs", json={}).status_code == 503
    object.__setattr__(web.settings, "cron_token", "secret")
    try:
        assert client.post("/api/runs", json={}, headers={"x-cron-token": "nope"}).status_code == 403
        r = client.post("/api/runs", json={}, headers={"x-cron-token": "secret"})
        assert r.status_code == 202 and r.json() == {"run_id": 1}
    finally:
        object.__setattr__(web.settings, "cron_token", "")


def test_runs_list_page(tmp_path):
    _, _, client = make(tmp_path, [SmartProvider()])
    client.post("/runs", data={"goal": ""})
    page = client.get("/runs").text
    assert "(정기 기본 계획)" not in page or "수동" in page
    assert "awaiting_review" in page
