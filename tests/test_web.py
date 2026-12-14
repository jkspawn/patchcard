from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from patchcard.models import NewsItem, ToolCall
from patchcard.seed import seed
from patchcard.web import create_app
from tests.fakesteam import DAY, FakeSteam, news_item, ts


@pytest.fixture
def ctx(tmp_path):
    fake = FakeSteam()
    app = create_app(database_url=f"sqlite:///{tmp_path / 'test.db'}", http_client=fake.client(),
                     sleep=lambda s: None)
    return fake, app, TestClient(app)


def recent_ts(days_ago: int) -> int:
    d = date.today() - timedelta(days=days_ago)
    return ts(d.year, d.month, d.day)


def test_root_redirects_and_empty_page_renders(ctx):
    _, _, client = ctx
    r = client.get("/")
    assert r.status_code == 200 and "워치리스트" in r.text
    assert "등록된 게임이 없어요" in r.text


def test_search_then_pick_adds_game(ctx):
    fake, _, client = ctx
    fake.search_items = [{"type": "app", "id": 1145350, "name": "Hades II"},
                         {"type": "app", "id": 1145360, "name": "Hades"}]
    r = client.post("/watchlist/search", data={"term": "hades"})
    assert "Hades II" in r.text and "이 게임 추가" in r.text
    assert r.headers["HX-Trigger"] == "toolcalls-changed"

    r = client.post("/watchlist", data={"appid": "1145360", "name": "Hades"})
    assert "Hades을(를) 추가했어요" in r.text
    assert 'id="candidates" hx-swap-oob="true"' in r.text

    r = client.post("/watchlist", data={"appid": "1145360", "name": "Hades"})
    assert "이미 등록된 게임" in r.text


def test_search_failure_offers_manual_fallback(ctx):
    fake, _, client = ctx
    import httpx
    for _ in range(3):
        fake.fail_next("storesearch", lambda r: httpx.Response(503))
    r = client.post("/watchlist/search", data={"term": "x"})
    assert "검색 실패 (http_error)" in r.text and "직접 입력" in r.text


def test_manual_add_validates_input(ctx):
    _, _, client = ctx
    assert "appid는 양의 정수" in client.post("/watchlist", data={"appid": "abc", "name": "X"}).text
    assert "게임 이름을 입력" in client.post("/watchlist", data={"appid": "10", "name": " "}).text


def test_watchlist_cap_is_ten(ctx):
    _, _, client = ctx
    for i in range(10):
        client.post("/watchlist", data={"appid": str(1000 + i), "name": f"G{i}"})
    r = client.post("/watchlist", data={"appid": "2000", "name": "Eleventh"})
    assert "최대 10개" in r.text


def test_remove_hides_game_and_readd_reactivates(ctx):
    _, _, client = ctx
    client.post("/watchlist", data={"appid": "570", "name": "Dota 2"})
    r = client.post("/watchlist/570/remove")
    assert "제거했어요" in r.text and "Dota 2</strong>" not in r.text
    r = client.post("/watchlist", data={"appid": "570", "name": "Dota 2"})
    assert "Dota 2</strong>" in r.text


def test_collect_stores_cleaned_items_and_is_idempotent(ctx):
    fake, app, client = ctx
    client.post("/watchlist", data={"appid": "570", "name": "Dota 2"})
    fake.news[570] = [
        news_item("new1", recent_ts(1), title="Dota 2 Update", tags=["patchnotes"],
                  contents="[p][b]Bex[/b] damage 60 → 55[/p][p][img src=\"{STEAM_CLAN_IMAGE}/1/a.jpg\"][/img][/p]"),
        news_item("new2", recent_ts(3), title="Winter Event"),
        news_item("old", recent_ts(30), title="Too old"),
    ]
    r = client.post("/watchlist/570/collect")
    assert r.status_code == 200
    assert "공지 2건을 가져왔어요. 새로 저장 2건" in r.text
    assert "Dota 2 Update" in r.text and "Too old" not in r.text
    assert "patchnotes" in r.text

    with app.state.session_factory() as s:
        item = s.get(NewsItem, "new1")
        assert item.clean_text == "Bex damage 60 → 55"
        assert item.status == "cleaned"

    r = client.post("/watchlist/570/collect")
    assert "새로 저장 0건, 이미 있던 공지 2건" in r.text


def test_collect_failure_is_shown_and_logged(ctx):
    fake, app, client = ctx
    import httpx
    client.post("/watchlist", data={"appid": "570", "name": "Dota 2"})
    for _ in range(3):
        fake.fail_next("GetNewsForApp", lambda r: httpx.Response(500))
    r = client.post("/watchlist/570/collect")
    assert "수집 실패 (http_error)" in r.text
    r = client.get("/partials/toolcalls")
    assert "실패 · http_error" in r.text


def test_collect_rejects_unknown_game(ctx):
    _, _, client = ctx
    assert client.post("/watchlist/42/collect").status_code == 404


def test_seed_is_idempotent_and_page_shows_profile(ctx):
    _, app, client = ctx
    with app.state.session_factory() as s:
        assert seed(s) == (8, True)
        assert seed(s) == (0, False)
    r = client.get("/watchlist")
    assert "Project Ember" in r.text and "Marvel Rivals" in r.text and "8 / 10개" in r.text
