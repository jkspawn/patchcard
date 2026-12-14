from datetime import date

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from patchcard.db import Base, make_engine
from patchcard.models import ToolCall
from patchcard.tools.base import RetryPolicy, ToolError, ToolRunner
from patchcard.tools.steam import SteamClient
from tests.fakesteam import DAY, FakeSteam, news_item, ts


@pytest.fixture
def env():
    engine = make_engine("sqlite://")
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(engine)
    fake = FakeSteam()
    steam = SteamClient(fake.client())
    sleeps: list[float] = []
    runner = ToolRunner(steam.tools(), SessionLocal, retry=RetryPolicy(attempts=3, base_delay=0.5),
                        sleep=sleeps.append)
    return fake, runner, SessionLocal, sleeps


def logs(SessionLocal):
    with SessionLocal() as s:
        return list(s.scalars(select(ToolCall).order_by(ToolCall.id)))


def test_search_filters_non_apps_and_limits_to_five(env):
    fake, runner, *_ = env
    fake.search_items = [{"type": "bundle", "id": 1, "name": "Bundle"}] + [
        {"type": "app", "id": 100 + i, "name": f"Game {i}"} for i in range(7)]
    out = runner.call("steam_search_app", {"term": "game"})
    assert [c.appid for c in out.candidates] == [100, 101, 102, 103, 104]


def test_search_drops_soundtracks(env):
    fake, runner, *_ = env
    fake.search_items = [{"type": "app", "id": 1, "name": "Hades II"},
                         {"type": "app", "id": 2, "name": "Hades II Original Soundtrack"},
                         {"type": "app", "id": 3, "name": "Hades OST"}]
    out = runner.call("steam_search_app", {"term": "hades"})
    assert [c.name for c in out.candidates] == ["Hades II"]


def test_fetch_news_filters_by_since_and_sorts_newest_first(env):
    fake, runner, *_ = env
    fake.news[570] = [news_item("a", ts(2026, 12, 1)), news_item("b", ts(2026, 12, 10)),
                      news_item("c", ts(2026, 12, 8))]
    out = runner.call("steam_fetch_news", {"appid": 570, "since": "2026-12-05"})
    assert [i.gid for i in out.items] == ["b", "c"]
    assert out.truncated is False
    req = fake.requests[0]
    assert req.url.params["feeds"] == "steam_community_announcements"
    assert req.url.params["maxlength"] == "0"


def test_fetch_news_drops_external_feeds(env):
    fake, runner, *_ = env
    fake.news[570] = [news_item("press", ts(2026, 12, 10), feedname="PlayGround.ru"),
                      news_item("official", ts(2026, 12, 10, 13))]
    out = runner.call("steam_fetch_news", {"appid": 570, "since": date(2026, 12, 1)})
    assert [i.gid for i in out.items] == ["official"]


def test_fetch_news_paginates_with_enddate(env):
    fake, runner, *_ = env
    start = ts(2026, 12, 13)
    fake.news[730] = [news_item(f"g{i}", start - i * 3600) for i in range(30)]  # 30건, 모두 기간 안
    out = runner.call("steam_fetch_news", {"appid": 730, "since": "2026-12-01", "limit": 20})
    assert len(out.items) == 20
    assert out.truncated is True  # 30건 중 20건만
    assert len([r for r in fake.requests if "GetNewsForApp" in r.url.path]) == 2
    assert "enddate" in fake.requests[1].url.params


def test_retries_server_errors_then_succeeds(env):
    fake, runner, SessionLocal, sleeps = env
    fake.news[570] = [news_item("a", ts(2026, 12, 10))]
    fake.fail_next("GetNewsForApp", lambda r: httpx.Response(502))
    fake.fail_next("GetNewsForApp", lambda r: httpx.Response(503))
    out = runner.call("steam_fetch_news", {"appid": 570, "since": "2026-12-01"})
    assert [i.gid for i in out.items] == ["a"]
    assert sleeps == [0.5, 1.0]
    [log] = logs(SessionLocal)
    assert log.ok and log.attempts == 3


def test_gives_up_after_max_attempts_and_logs_failure(env):
    fake, runner, SessionLocal, sleeps = env
    for _ in range(3):
        fake.fail_next("GetNewsForApp", lambda r: httpx.Response(500))
    with pytest.raises(ToolError) as ei:
        runner.call("steam_fetch_news", {"appid": 570, "since": "2026-12-01"})
    assert ei.value.kind == "http_error"
    [log] = logs(SessionLocal)
    assert not log.ok and log.attempts == 3 and log.error_kind == "http_error"


def test_not_found_is_not_retried(env):
    fake, runner, SessionLocal, sleeps = env
    fake.fail_next("GetNewsForApp", lambda r: httpx.Response(403))
    with pytest.raises(ToolError) as ei:
        runner.call("steam_fetch_news", {"appid": 999999999, "since": "2026-12-01"})
    assert ei.value.kind == "not_found"
    assert sleeps == []


def test_timeout_is_retried(env):
    fake, runner, _, sleeps = env
    fake.news[570] = []

    def boom(request):
        raise httpx.ReadTimeout("slow", request=request)

    fake.fail_next("GetNewsForApp", boom)
    out = runner.call("steam_fetch_news", {"appid": 570, "since": "2026-12-01"})
    assert out.items == [] and sleeps == [0.5]


def test_bad_shape_becomes_bad_response(env):
    fake, runner, *_ = env
    for _ in range(3):
        fake.fail_next("GetNewsForApp", lambda r: httpx.Response(200, json={"unexpected": True}))
    with pytest.raises(ToolError) as ei:
        runner.call("steam_fetch_news", {"appid": 570, "since": "2026-12-01"})
    assert ei.value.kind == "bad_response"


def test_invalid_input_is_rejected_before_any_request(env):
    fake, runner, SessionLocal, _ = env
    with pytest.raises(ToolError) as ei:
        runner.call("steam_fetch_news", {"appid": -1, "since": "not-a-date", "limit": 99})
    assert ei.value.kind == "invalid_input"
    assert fake.requests == []
    [log] = logs(SessionLocal)
    assert log.error_kind == "invalid_input"


def test_unknown_tool(env):
    _, runner, *_ = env
    with pytest.raises(ToolError) as ei:
        runner.call("send_discord", {})
    assert ei.value.kind == "unknown_tool"


def test_declarations_have_schemas(env):
    _, runner, *_ = env
    decls = {d["name"]: d for d in runner.declarations()}
    assert set(decls) == {"steam_search_app", "steam_fetch_news"}
    assert "appid" in decls["steam_fetch_news"]["parameters"]["properties"]
    assert decls["steam_fetch_news"]["description"]
